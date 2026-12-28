<script setup lang="ts">
// 新手引导的画面（页面是同目录的 Welcome.vue）。
//
// 两问：主要用知是做什么，然后介绍平台的「新手题」空间。空间里摆着四道题：活动主页
// 网页、汇报 PPT、高中讲题网页，和「自己写第一件事」（后端
// `app/domain/onboarding/starters.py`）。这里按身份标一道「推荐」，不替人挑：点一道就
// 打开它，点「去新手题空间」就进空间自己看题。两样都先让人成为空间成员，题在题目页领。
// 右边是一个缩小的窗口，随回答长出来。称呼用注册时填的昵称，邀请队友和换电脑都在项目
// 里做，这里不问。交出回答、进空间由页面做（Welcome.vue），这里只画两问。
import type { OnboardingAnswers, StarterKey, WorkRole } from '@/api'

import { computed, ref } from 'vue'

import BaseButton from '@/components/base/BaseButton.vue'
import BrandLockup from '@/components/common/BrandLockup.vue'
import ProjectAvatar from '@/components/common/ProjectAvatar.vue'
import { t } from '@/i18n'

/** 两问的回答。`skipAll` 是跳过了引导：只建一个以名字命名的项目，不记身份。 */
export interface WelcomeFinish {
  answers: OnboardingAnswers
  skipAll: boolean
  /** 点的是哪一道新手题；没点（去空间里自己挑）就没有。 */
  starter?: StarterKey
}

const props = defineProps<{
  /** 从帮助菜单再走一遍：回答预填上次的，没有「跳过引导」。 */
  again?: boolean
  /** 账号上已有的：预填身份和单位，名字用来给跳过时的项目起名。 */
  me: { username: string; nickname?: string | null; work_role?: string | null; organization?: string | null } | null
  busy: boolean
  /** 上一次没成的原因；空串表示没有。 */
  failure: string
}>()
const emit = defineEmits<{ finish: [WelcomeFinish]; exit: [] }>()
const again = props.again
const me = props.me

const ROLES: WorkRole[] = ['student', 'highschool', 'teacher', 'office', 'research', 'maker', 'other']
const ROLE_ICONS: Record<WorkRole, string> = {
  student: 'mdi-school-outline',
  highschool: 'mdi-bag-personal-outline',
  teacher: 'mdi-human-male-board',
  office: 'mdi-briefcase-outline',
  research: 'mdi-flask-outline',
  maker: 'mdi-rocket-launch-outline',
  other: 'mdi-dots-horizontal',
}

// 四道新手题（文案在 welcome.starter.<键>）。按交出的东西分题，身份只决定标哪道「推荐」、
// 排第一；「自己写第一件事」总在最后。点一道直接打开它。
const MADE: StarterKey[] = ['web', 'slides', 'lesson']
const STARTER_ICONS: Record<StarterKey, string> = {
  web: 'mdi-web',
  slides: 'mdi-presentation',
  lesson: 'mdi-chart-bell-curve-cumulative',
  own: 'mdi-pencil-outline',
}
const STARTER_FOR_ROLE: Record<WorkRole, StarterKey> = {
  student: 'web',
  highschool: 'lesson',
  teacher: 'slides',
  office: 'slides',
  research: 'slides',
  maker: 'web',
  other: 'web',
}

const step = ref(1)
const LAST = 2
const role = ref<WorkRole | null>((me?.work_role as WorkRole | null | undefined) ?? null)
const organization = ref(me?.organization ?? '')
const recommended = computed<StarterKey>(() => STARTER_FOR_ROLE[role.value ?? 'other'])
const starterOrder = computed<StarterKey[]>(() => [
  recommended.value,
  ...MADE.filter((k) => k !== recommended.value),
  'own',
])
const starterText = (key: StarterKey, part: 'label' | 'hint' | 'yields') => t(`welcome.starter.${key}.${part}`)
// 跳过引导时建的那个项目：每走一遍引导选一次 id，重试补完同一个项目。
const projectId = crypto.randomUUID()

const displayName = computed(() => me?.nickname?.trim() || me?.username || '')
const fallbackName = computed(() => t('welcome.preview.nameFallback', { name: displayName.value }))
const aboutLine = computed(() =>
  [role.value && role.value !== 'other' ? t(`welcome.role.${role.value}Hint`) : '', organization.value.trim()]
    .filter(Boolean)
    .join(t('welcome.preview.aboutSep'))
)

function pickRole(next: WorkRole) {
  role.value = next
}

function finish(skipAll = false, starter?: StarterKey) {
  emit('finish', {
    answers: skipAll
      ? { project_id: projectId, project_name: fallbackName.value, intent: '' }
      : { work_role: role.value, organization: organization.value, to_starters: true },
    skipAll,
    starter,
  })
}
</script>

<template>
  <div class="welcome">
    <main class="welcome__main">
      <BrandLockup class="welcome__brand" />
      <div class="welcome__form">
        <div class="welcome__steps">
          <div class="welcome__bar" aria-hidden="true">
            <i v-for="n in LAST" :key="n" :class="{ on: n <= step }" />
          </div>
          <span class="t-meta">{{ t('welcome.stepOf', { n: step, total: LAST }) }}</span>
        </div>

        <Transition name="m-swap" mode="out-in">
          <div v-if="step === 1" key="role" class="welcome__step">
            <p class="welcome__intro">{{ t('welcome.intro') }}</p>
            <h1 class="t-page-title">{{ t('welcome.role.q') }}</h1>
            <p class="welcome__why">{{ t('welcome.role.why') }}</p>
            <div class="welcome__options">
              <button
                v-for="r in ROLES"
                :key="r"
                type="button"
                class="welcome__option"
                :aria-pressed="role === r"
                @click="pickRole(r)"
              >
                <span class="welcome__icon"><v-icon :icon="ROLE_ICONS[r]" size="20" /></span>
                <span class="welcome__label">
                  <span class="t-title">{{ t(`welcome.role.${r}`) }}</span>
                  <span v-if="r !== 'other'" class="welcome__hint">{{ t(`welcome.role.${r}Hint`) }}</span>
                </span>
              </button>
            </div>
            <label class="welcome__field" for="welcome-org">
              <span class="welcome__field-label">{{ t('welcome.role.org') }}</span>
              <input id="welcome-org" v-model="organization" class="welcome__input" autocomplete="off" />
            </label>
          </div>

          <div v-else key="starter" class="welcome__step">
            <h1 class="t-page-title">{{ t('welcome.starter.q') }}</h1>
            <p class="welcome__why">{{ t('welcome.starter.why') }}</p>
            <ul class="welcome__options welcome__options--stack" :aria-label="t('welcome.starter.list')">
              <li v-for="key in starterOrder" :key="key">
                <button type="button" class="welcome__option" :disabled="busy" @click="finish(false, key)">
                  <span class="welcome__icon"><v-icon :icon="STARTER_ICONS[key]" size="20" /></span>
                  <span class="welcome__label">
                    <span class="t-title">
                      {{ starterText(key, 'label') }}
                      <span v-if="key === recommended" class="welcome__tag">{{
                        t('welcome.starter.recommended')
                      }}</span>
                    </span>
                    <span class="welcome__hint">{{ starterText(key, 'hint') }}</span>
                    <span class="welcome__hint">{{
                      t('welcome.starter.yields', { what: starterText(key, 'yields') })
                    }}</span>
                  </span>
                </button>
              </li>
            </ul>
          </div>
        </Transition>

        <Transition v-if="failure" name="m-fade" appear>
          <p class="welcome__failure" role="alert">{{ failure }}</p>
        </Transition>

        <div class="welcome__foot">
          <!-- 第一次走的时候有「跳过引导」（建一个占位项目）；从帮助菜单再看一遍的那次
               没有项目要建，给的是「退出引导」：看完就走，什么都不改。 -->
          <BaseButton v-if="step === 1 && !again" kind="ghost" :disabled="busy" @click="finish(true)">
            {{ t('welcome.skipAll') }}
          </BaseButton>
          <BaseButton v-else-if="again" kind="ghost" :disabled="busy" @click="emit('exit')">
            {{ t('welcome.exit') }}
          </BaseButton>
          <span v-else />
          <span class="welcome__go">
            <BaseButton v-if="step > 1" kind="ghost" :disabled="busy" @click="step -= 1">
              {{ t('welcome.back') }}
            </BaseButton>
            <BaseButton v-if="step < LAST" kind="primary" @click="step += 1">
              {{ t('welcome.next') }}
            </BaseButton>
            <BaseButton v-else kind="primary" :loading="busy" @click="finish()">
              {{ busy ? t('welcome.finishing') : t('welcome.starter.go') }}
            </BaseButton>
          </span>
        </div>
      </div>
    </main>

    <!-- 右边是一个缩小的知是窗口。第一问时是「你」：芝士知道你是谁；第二问时是新手题
         空间：侧栏里会多出这一格，四道题摆在里面。 -->
    <aside class="welcome__preview" :aria-label="t('welcome.preview.title')">
      <p class="t-eyebrow">{{ step >= 2 ? t('welcome.starter.space') : t('welcome.preview.title') }}</p>
      <div class="welcome__window">
        <div class="welcome__rail">
          <ProjectAvatar
            :id="step >= 2 ? 'starters' : projectId"
            :name="step >= 2 ? t('welcome.starter.space') : fallbackName"
            :size="28"
          />
        </div>
        <div class="welcome__side">
          <Transition name="m-swap" mode="out-in">
            <div v-if="step >= 2" key="starters" class="welcome__navs">
              <p class="t-title welcome__pname">{{ t('welcome.starter.space') }}</p>
              <p v-for="key in starterOrder" :key="key" class="welcome__nav" :class="{ on: key === recommended }">
                <v-icon :icon="STARTER_ICONS[key]" size="14" />{{ starterText(key, 'label') }}
              </p>
            </div>
            <div v-else key="project" class="welcome__navs">
              <p class="t-title welcome__pname">{{ fallbackName }}</p>
              <p class="welcome__nav">
                <v-icon icon="mdi-view-dashboard-outline" size="14" />{{ t('navigation.project.overview') }}
              </p>
              <p class="welcome__nav">
                <v-icon icon="mdi-folder-outline" size="14" />{{ t('navigation.project.library') }}
              </p>
              <p class="welcome__nav on"><span class="welcome__hash">#</span>{{ t('navigation.project.general') }}</p>
            </div>
          </Transition>
        </div>
        <dl class="welcome__facts">
          <dt>{{ t('welcome.preview.members') }}</dt>
          <dd>{{ displayName }} · {{ t('work.room.defaultAgentName') }}</dd>
          <template v-if="aboutLine">
            <dt>{{ t('welcome.preview.about') }}</dt>
            <dd>{{ t('welcome.preview.aboutLine', { name: displayName, about: aboutLine }) }}</dd>
          </template>
        </dl>
      </div>
      <p class="welcome__why">{{ step >= 2 ? t('welcome.starter.hint') : t('welcome.preview.hint') }}</p>
    </aside>
  </div>
</template>

<style scoped>
.welcome {
  min-height: 100%;
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(360px, 42%);
  background: var(--surface);
}
.welcome__main {
  display: flex;
  flex-direction: column;
  padding: 28px 48px;
  min-width: 0;
}
.welcome__brand {
  height: 28px;
}
.welcome__form {
  flex: 1;
  width: min(560px, 100%);
  margin: 0 auto;
  padding: 40px 0 24px;
  display: flex;
  flex-direction: column;
  justify-content: center;
  gap: 16px;
}
.welcome__step {
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.welcome__field {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.welcome__field-label {
  color: var(--muted);
  font-size: 13px;
  font-weight: 600;
}
.welcome__input {
  width: 100%;
  height: 44px;
  padding: 0 14px;
  border: 1px solid var(--line-2);
  border-radius: var(--radius-lg);
  background: var(--surface);
  color: var(--ink);
  font: inherit;
  outline: none;
  transition: border-color var(--dur-quick) var(--ease-out);
}
.welcome__input::placeholder {
  color: var(--faint);
}
.welcome__input:hover {
  border-color: var(--muted);
}
.welcome__input:focus-visible {
  border-color: var(--ink);
  box-shadow: inset 0 0 0 1px var(--ink);
}
.welcome__steps {
  display: flex;
  align-items: center;
  gap: 12px;
}
.welcome__bar {
  display: flex;
  gap: 4px;
}
.welcome__bar i {
  width: 32px;
  height: 4px;
  border-radius: var(--radius-pill);
  background: var(--line-2);
  transition: background-color var(--dur-base) var(--ease-standard);
}
.welcome__bar i.on {
  background: var(--ink);
}
.welcome__intro {
  margin: 0;
  color: var(--muted);
}
.welcome__why {
  margin: 0;
  color: var(--faint);
}
.welcome__options {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}
.welcome__options--stack {
  grid-template-columns: minmax(0, 1fr);
  margin: 0;
  padding: 0;
  list-style: none;
}
.welcome__option {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  text-align: left;
  padding: 14px;
  border: 1px solid var(--line-2);
  border-radius: var(--radius-lg);
  background: var(--surface);
  cursor: pointer;
  transition:
    border-color var(--dur-quick) var(--ease-standard),
    box-shadow var(--dur-quick) var(--ease-standard),
    background-color var(--dur-quick) var(--ease-standard);
}
.welcome__option:hover {
  background: var(--fill);
}
.welcome__option[aria-pressed='true'] {
  border-color: var(--ink);
  box-shadow: inset 0 0 0 1px var(--ink);
}
.welcome__options--stack .welcome__option {
  width: 100%;
}
.welcome__icon {
  flex: none;
  display: grid;
  place-items: center;
  width: 36px;
  height: 36px;
  border-radius: var(--radius-md);
  background: var(--fill);
  color: var(--muted);
  transition:
    background-color var(--dur-quick) var(--ease-standard),
    color var(--dur-quick) var(--ease-standard);
}
.welcome__option[aria-pressed='true'] .welcome__icon {
  background: var(--ink);
  color: var(--surface);
}
.welcome__label {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}
.welcome__hint {
  color: var(--faint);
  font-size: 13px;
}
.welcome__tag {
  margin-left: 6px;
  padding: 1px 6px;
  border-radius: 4px;
  background: var(--accent-wash);
  color: var(--accent-ink);
  font-size: 11px;
  font-weight: 500;
  vertical-align: 2px;
}
.welcome__failure {
  color: var(--danger);
  margin: 0;
}
.welcome__foot {
  padding-top: 8px;
  display: flex;
  align-items: center;
  gap: 8px;
}
.welcome__go {
  margin-left: auto;
  display: flex;
  gap: 8px;
}
.welcome__preview {
  background: var(--canvas);
  border-left: 1px solid var(--line);
  padding: 32px;
  display: flex;
  flex-direction: column;
  justify-content: center;
  gap: 12px;
}
.welcome__window {
  display: grid;
  grid-template-columns: 44px 150px minmax(0, 1fr);
  border: 1px solid var(--line-2);
  border-radius: var(--radius-lg);
  background: var(--surface);
  box-shadow: var(--shadow-2);
  overflow: hidden;
  min-height: 260px;
}
.welcome__rail {
  background: var(--canvas);
  border-right: 1px solid var(--line);
  padding: 12px 0;
  display: flex;
  justify-content: center;
}
.welcome__side {
  border-right: 1px solid var(--line);
  padding: 12px 10px;
  min-width: 0;
}
.welcome__navs {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.welcome__pname {
  margin: 0 0 6px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.welcome__nav {
  margin: 0;
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 3px 6px;
  border-radius: var(--radius-sm);
  color: var(--muted);
  font-size: 13px;
}
.welcome__nav.on {
  background: var(--fill-2);
  color: var(--ink);
  font-weight: 600;
}
.welcome__hash {
  width: 14px;
  text-align: center;
  color: var(--faint);
}
.welcome__facts {
  margin: 0;
  padding: 14px;
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  align-content: start;
  gap: 6px 10px;
  font-size: 13px;
}
.welcome__facts dt {
  color: var(--faint);
}
.welcome__facts dd {
  margin: 0;
  color: var(--text);
  overflow-wrap: anywhere;
}
@media (max-width: 900px) {
  .welcome {
    grid-template-columns: minmax(0, 1fr);
  }
  .welcome__preview {
    border-left: 0;
    border-top: 1px solid var(--line);
    padding: 20px 16px;
  }
  .welcome__main {
    padding: 20px 16px;
  }
  .welcome__options {
    grid-template-columns: minmax(0, 1fr);
  }
  .welcome__window {
    grid-template-columns: 44px minmax(0, 1fr);
  }
  .welcome__side {
    display: none;
  }
}
</style>
