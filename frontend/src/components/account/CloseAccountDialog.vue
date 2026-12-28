<script setup lang="ts">
// 注销账号的那一只弹窗：表单弹窗（docs/design-system.md §3.7），桌面 560px，手机上一整页
// （§10.5）。打开它的页面先读一次「注销会停掉什么」（`GET /users/me/close-preview`），读到
// 什么这里就画什么，两种样子：
//
//   - 还是某些团队唯一的所有者：「暂时不能注销」，每个团队一行，写卡在哪，按钮直接去能
//     处理的那一页。团队里还有其他成员时只给「转让所有权」：转让以后另外两条也不挡了。
//   - 否则：一行红底说后果，再分两组列会停下的东西——模型连接、「个人」里的设备——每组
//     超过 3 个折起来；最下面输入用户名，「永久注销」。
//
// 清单没读出来时不能注销：人没看到会停掉什么，就不让按。数据从 prop 进，确认和重试往上报，
// 跳转只是 NavLink 的去处，取数和路由都在页面那一层。
import type {
  CloseBlockingTeam,
  ClosePreview,
  ClosePreviewAssistant,
  ClosePreviewConnection,
  ClosePreviewTeam,
} from '@/types/apiUsers'

import { computed, ref, useId, watch } from 'vue'
import { useDisplay } from 'vuetify'

import BaseButton from '@/components/base/BaseButton.vue'
import BaseLoadError from '@/components/base/BaseLoadError.vue'
import AdaptiveDialog from '@/components/common/AdaptiveDialog.vue'
import NavLink from '@/components/common/NavLink.vue'
import UserAvatar from '@/components/common/UserAvatar.vue'
import i18n, { t } from '@/i18n'

const open = defineModel<boolean>({ required: true })

const props = defineProps<{
  username: string
  /** What closing would stop and which teams hold it; null until it is read. */
  preview: ClosePreview | null
  /** The preview is being read. */
  loading: boolean
  /** The preview could not be read: closing stays disabled until it is. */
  failed: boolean
  closing: boolean
  /** Why the server refused to close the account, kept here until the dialog closes. */
  error: string
}>()

const emit = defineEmits<{ confirm: [username: string]; retry: [] }>()

/** How many rows a group shows before it folds the rest behind 「还有 N 个」. */
const FOLD_AFTER = 3

const { mdAndUp } = useDisplay()
const fieldId = `close-account-username-${useId()}`
const formId = `close-account-form-${useId()}`

const typed = ref('')
const showAllConnections = ref(false)
const showAllComputers = ref(false)
watch(open, (now) => {
  if (now) return
  typed.value = ''
  showAllConnections.value = false
  showAllComputers.value = false
})

const blocking = computed(() => props.preview?.blocking_teams ?? [])
const blocked = computed(() => blocking.value.length > 0)
const connections = computed(() => props.preview?.model_connections ?? [])
const computers = computed(() => props.preview?.computers ?? [])
const shownConnections = computed(() =>
  showAllConnections.value ? connections.value : connections.value.slice(0, FOLD_AFTER)
)
const shownComputers = computed(() => (showAllComputers.value ? computers.value : computers.value.slice(0, FOLD_AFTER)))
const nothingStops = computed(() => !connections.value.length && !computers.value.length)

const title = computed(() =>
  blocked.value ? t('account.security.closeBlockedTitle') : t('account.security.closeDialogTitle')
)
const usernameMatches = computed(
  () => !!props.username && typed.value.trim().toLowerCase() === props.username.toLowerCase()
)
// Nothing is closed that the person has not seen the list for, and once is enough.
const canConfirm = computed(
  () => !!props.preview && !props.loading && !props.failed && !props.closing && !blocked.value && usernameMatches.value
)

function submit() {
  if (canConfirm.value) emit('confirm', typed.value.trim())
}

function teamLabel(team: ClosePreviewTeam): string {
  return team.personal ? t('account.security.closePersonalTeam') : team.name
}

function connectionName(c: ClosePreviewConnection): string {
  if (c.name) return c.name
  if (c.kind === 'api_key') return `${t('account.modelConnections.apiKey')} ····${c.key_last4 ?? ''}`
  if (c.kind === 'model_service') return t('account.modelConnections.modelService', { model: c.model ?? '' })
  // 订阅档位按厂商的写法首字母大写（max → Max），和「模型」页一样。
  const plan = c.subscription_type ?? ''
  if (!plan) return t('account.modelConnections.subscriptionNoPlan')
  return t('account.modelConnections.subscription', { plan: plan.charAt(0).toUpperCase() + plan.slice(1) })
}

const KIND_LABEL: Record<ClosePreviewConnection['kind'], () => string> = {
  subscription: () => t('account.security.closeKindSubscription'),
  api_key: () => t('account.security.closeKindApiKey'),
  model_service: () => t('account.security.closeKindModelService'),
}

function connectionKind(c: ClosePreviewConnection): string {
  const kind = KIND_LABEL[c.kind]()
  return c.personal ? kind : `${kind} · ${t('account.security.closeTeamConnection')}`
}

/** The shared team that has to log its own subscription in again. */
function relogTeam(c: ClosePreviewConnection): string {
  return c.teams
    .filter((team) => !team.personal)
    .map((team) => team.name)
    .join(listSeparator.value)
}

// Two teammates with one name are told apart by their project.
const sharedNames = computed(() => {
  const seen = new Map<string, Set<string>>()
  for (const c of connections.value)
    for (const a of c.assistants) seen.set(a.name, (seen.get(a.name) ?? new Set()).add(a.id))
  return new Set([...seen].filter(([, ids]) => ids.size > 1).map(([name]) => name))
})

function assistantName(a: ClosePreviewAssistant): string {
  return sharedNames.value.has(a.name)
    ? t('account.security.closeAssistantInProject', { name: a.name, project: a.project })
    : a.name
}

/** The names, joined the way the reader's language joins a list, each kept apart so it can be set in bold. */
function assistantParts(assistants: ClosePreviewAssistant[]): { text: string; name: boolean }[] {
  const names = assistants.map(assistantName)
  const locale = String(i18n.global.locale.value)
  return new Intl.ListFormat(locale, { type: 'conjunction', style: locale.startsWith('zh') ? 'narrow' : 'long' })
    .formatToParts(names)
    .map((part) => ({ text: part.value, name: part.type === 'element' }))
}

const listSeparator = computed(() => {
  const locale = String(i18n.global.locale.value)
  const parts = new Intl.ListFormat(locale, { type: 'unit', style: 'narrow' }).formatToParts(['a', 'b'])
  return parts.find((part) => part.type === 'literal')?.value ?? ', '
})

// A sentence with one part set in bold: the words either side of that part.
const HOLE = '\u0000'
function around(key: 'account.security.closeAssistants' | 'account.security.closeTypeName', name: string) {
  const [before = '', after = ''] = t(key, { [name]: HOLE }).split(HOLE)
  return [before, after] as const
}
const assistantsLine = computed(() => around('account.security.closeAssistants', 'list'))
const typeNameLine = computed(() => around('account.security.closeTypeName', 'username'))

type Fix = { key: string; label: string; to: string }

/** What a blocking team offers to do about it, each a way to the page where it is done. */
function fixes(team: CloseBlockingTeam): Fix[] {
  if (!team.handle) return []
  const base = `/teams/${encodeURIComponent(team.handle)}`
  if (team.has_other_members)
    return [{ key: 'transfer', label: t('account.security.closeFixTransfer'), to: `${base}/leave` }]
  const out: Fix[] = []
  if (team.pending_invitations > 0)
    out.push({
      key: 'invites',
      label: t('account.security.closeFixInvites'),
      to: `${base}/members?tab=invitations`,
    })
  if (team.open_to_join)
    out.push({ key: 'approval', label: t('account.security.closeFixApproval'), to: `${base}/members?tab=join` })
  return out
}

function reasons(team: CloseBlockingTeam): string[] {
  return [
    team.has_other_members && t('account.security.closeReasonMembers'),
    team.pending_invitations > 0 && t('account.security.closeReasonInvited'),
    team.open_to_join && t('account.security.closeReasonOpen'),
  ].filter((reason): reason is string => !!reason)
}
</script>

<template>
  <AdaptiveDialog
    v-model="open"
    :title="title"
    size="md"
    :cancel-label="blocked ? t('account.security.closeClose') : undefined"
    :close-disabled="closing"
  >
    <div class="cad">
      <div v-if="loading && !preview" class="cad__loading">
        <v-progress-circular indeterminate size="24" />
      </div>

      <BaseLoadError v-else-if="failed" :title="t('account.security.closePreviewFailed')" @retry="emit('retry')" />

      <!-- Still the only owner of some teams: say what holds each, and where to sort it out. -->
      <template v-else-if="blocked">
        <p class="cad__lead cad__lead--warn">
          <v-icon icon="mdi-alert-circle" size="16" aria-hidden="true" />
          <span>{{ t('account.security.closeBlockedLead') }}</span>
        </p>
        <ul class="cad__list">
          <li v-for="team in blocking" :key="team.id" class="cad-team" :data-team="team.id">
            <div class="cad-team__top">
              <UserAvatar kind="org" :name="team.name" :seed="team.handle ?? ''" size="24" />
              <span class="cad-team__name">{{ team.name }}</span>
            </div>
            <div class="cad-chips cad-team__indent">
              <span v-for="reason in reasons(team)" :key="reason" class="cad-chip">{{ reason }}</span>
            </div>
            <div v-if="fixes(team).length" class="cad-team__fix cad-team__indent">
              <NavLink
                v-for="fix in fixes(team)"
                :key="fix.key"
                :to="fix.to"
                class="cad-link"
                :data-fix="fix.key"
                @click="open = false"
              >
                {{ fix.label }}<v-icon icon="mdi-arrow-right" size="14" aria-hidden="true" />
              </NavLink>
            </div>
          </li>
        </ul>
      </template>

      <Transition v-else-if="preview" name="m-fade" appear>
        <form :id="formId" class="cad__form" @submit.prevent="submit">
          <p class="cad__lead cad__lead--danger">
            <v-icon icon="mdi-alert-circle" size="16" aria-hidden="true" />
            <span>{{ nothingStops ? t('account.security.closeLeadEmpty') : t('account.security.closeLead') }}</span>
          </p>

          <section v-if="connections.length" class="cad-group" :aria-label="t('account.security.closeConnections')">
            <h3 class="cad-group__head">
              <span class="cad-group__title">{{ t('account.security.closeConnections') }}</span>
              <span class="cad-group__count">{{ connections.length }}</span>
            </h3>
            <ul class="cad__list">
              <li v-for="c in shownConnections" :key="c.id" class="cad-item" :data-connection="c.id">
                <div class="cad-item__top">
                  <span class="cad-item__name">{{ connectionName(c) }}</span>
                  <span class="cad-item__kind">{{ connectionKind(c) }}</span>
                </div>
                <div v-if="c.teams.length" class="cad-chips">
                  <span v-for="team in c.teams" :key="team.id" class="cad-chip">{{ teamLabel(team) }}</span>
                </div>
                <p v-if="c.logged_in_by_you" class="cad-item__warn">
                  {{ t('account.security.closeTeamLogin', { team: relogTeam(c) }) }}
                </p>
                <p v-if="c.assistants.length" class="cad-item__stops">
                  {{ assistantsLine[0]
                  }}<template v-for="(part, i) in assistantParts(c.assistants)" :key="i"
                    ><b v-if="part.name">{{ part.text }}</b
                    ><template v-else>{{ part.text }}</template></template
                  >{{ assistantsLine[1] }}
                </p>
              </li>
              <li v-if="connections.length > FOLD_AFTER" class="cad-item cad-item--more">
                <button type="button" class="cad-more" @click="showAllConnections = !showAllConnections">
                  {{
                    showAllConnections
                      ? t('account.security.closeLess')
                      : t('account.security.closeMore', { n: connections.length - FOLD_AFTER })
                  }}
                </button>
              </li>
            </ul>
          </section>

          <section v-if="computers.length" class="cad-group" :aria-label="t('account.security.closeComputers')">
            <h3 class="cad-group__head">
              <span class="cad-group__title">{{ t('account.security.closeComputers') }}</span>
              <span class="cad-group__count">{{ computers.length }}</span>
            </h3>
            <ul class="cad__list">
              <li v-for="m in shownComputers" :key="m.id" class="cad-device" :data-computer="m.id">
                <v-icon icon="mdi-laptop" size="18" class="cad-device__icon" aria-hidden="true" />{{ m.name }}
              </li>
              <li v-if="computers.length > FOLD_AFTER" class="cad-item cad-item--more">
                <button type="button" class="cad-more" @click="showAllComputers = !showAllComputers">
                  {{
                    showAllComputers
                      ? t('account.security.closeLess')
                      : t('account.security.closeMore', { n: computers.length - FOLD_AFTER })
                  }}
                </button>
              </li>
            </ul>
            <p class="cad-group__foot">{{ t('account.security.closeOtherTeamsStay') }}</p>
          </section>

          <div class="cad__confirm">
            <!-- Vuetify points the input's aria-labelledby at "<id>-label", as BaseField does. -->
            <label :id="`${fieldId}-label`" :for="fieldId" class="cad__label">
              {{ typeNameLine[0] }}<b class="cad__username">{{ username }}</b
              >{{ typeNameLine[1] }}
            </label>
            <!-- eslint-disable vuejs-accessibility/no-autofocus -- the person opened this dialog to fill this in; focus lands in the field they came for -->
            <v-text-field :id="fieldId" v-model="typed" autofocus autocomplete="off" hide-details class="cad__input" />
            <!-- eslint-enable vuejs-accessibility/no-autofocus -->
            <Transition v-if="error" name="m-fade" appear>
              <p class="cad__error" role="alert">{{ error }}</p>
            </Transition>
          </div>
        </form>
      </Transition>
    </div>

    <template v-if="!blocked" #actions>
      <BaseButton
        kind="danger"
        solid
        type="submit"
        :form="formId"
        :size="mdAndUp ? 'md' : 'lg'"
        :block="!mdAndUp"
        :disabled="!canConfirm"
        :loading="closing"
        @click.prevent="submit"
      >
        {{ t('account.security.closeConfirm') }}
      </BaseButton>
    </template>
  </AdaptiveDialog>
</template>

<style scoped>
.cad {
  display: flex;
  flex-direction: column;
  gap: 20px;
}
.cad__loading {
  display: flex;
  justify-content: center;
  padding: 24px 0;
}
.cad__form {
  display: flex;
  flex-direction: column;
  gap: 22px;
}
.cad__lead {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  margin: 0;
  padding: 9px 12px;
  border-radius: var(--radius-md);
  font-size: 13px;
}
.cad__lead .v-icon {
  flex-shrink: 0;
  margin-top: 2px;
}
.cad__lead--danger {
  background: var(--danger-wash);
  color: var(--danger-ink);
}
.cad__lead--warn {
  background: var(--warn-wash);
  color: var(--warn-ink);
}
.cad__list {
  margin: 0;
  padding: 0;
  list-style: none;
  border: 1px solid var(--line);
  border-radius: var(--radius-lg);
  overflow: hidden;
}
.cad-group {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.cad-group__head {
  display: flex;
  align-items: baseline;
  gap: 8px;
  margin: 0;
  font-size: 13px;
}
.cad-group__title {
  font-weight: 600;
  color: var(--ink);
}
.cad-group__count {
  color: var(--muted);
  font-weight: 400;
  font-variant-numeric: tabular-nums;
}
.cad-group__foot {
  margin: 0;
  font-size: 13px;
  color: var(--muted);
}
.cad-item {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 11px 14px;
}
.cad-item + .cad-item,
.cad-device + .cad-device,
.cad-device + .cad-item,
.cad-team + .cad-team {
  border-top: 1px solid var(--line);
}
.cad-item__top {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 8px;
}
.cad-item__name {
  font-size: 14px;
  font-weight: 500;
  color: var(--ink);
  overflow-wrap: anywhere;
}
.cad-item__kind {
  font-size: 13px;
  color: var(--muted);
}
.cad-item__warn,
.cad-item__stops {
  margin: 0;
  font-size: 13px;
}
.cad-item__warn {
  color: var(--warn-ink);
}
.cad-item__stops {
  color: var(--muted);
}
.cad-item__stops b {
  font-weight: 500;
  color: var(--text);
}
.cad-item--more {
  padding: 8px 14px;
}
.cad-more {
  padding: 0;
  border: 0;
  background: none;
  font: inherit;
  font-size: 13px;
  color: var(--muted);
  text-align: left;
  cursor: pointer;
}
.cad-more:hover {
  color: var(--text);
}
.cad-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}
.cad-chip {
  padding: 0 8px;
  border-radius: var(--radius-pill);
  background: var(--fill-2);
  color: var(--muted);
  font-size: 13px;
  line-height: var(--lh-14);
  white-space: nowrap;
}
.cad-device {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 9px 14px;
  font-size: 14px;
  color: var(--ink);
}
.cad-device__icon {
  color: var(--faint);
}
.cad-team {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px 14px;
}
.cad-team__top {
  display: flex;
  align-items: center;
  gap: 10px;
}
.cad-team__name {
  font-size: 14px;
  font-weight: 500;
  color: var(--ink);
}
.cad-team__indent {
  padding-left: 34px;
}
.cad-team__fix {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.cad-link {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 28px;
  padding: 0 10px;
  border: 1px solid var(--line-2);
  border-radius: var(--radius-md);
  background: var(--surface);
  color: var(--text);
  font-size: 13px;
  text-decoration: none;
  white-space: nowrap;
}
.cad-link:hover {
  background: var(--fill);
}
.cad-link .v-icon {
  color: var(--muted);
}
.cad__confirm {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding-top: 18px;
  border-top: 1px solid var(--line);
}
.cad__label {
  font-size: 13px;
  color: var(--text);
}
.cad__username {
  font-family: var(--font-mono);
  font-weight: 500;
  color: var(--ink);
}
.cad__input :deep(input) {
  font-family: var(--font-mono);
}
.cad__error {
  margin: 0;
  font-size: 13px;
  color: var(--danger-ink);
}
</style>
