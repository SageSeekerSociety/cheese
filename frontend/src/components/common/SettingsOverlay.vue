<script setup lang="ts">
// 设置的外框：盖在整个窗口上的一层，个人设置、空间设置、项目设置三处共用。
//
// 桌面上左边灰底是目录（上面写这是谁的设置），右边白底是这一页，左上角一颗 ← 关掉：
// 和全站的返回同款（无底无框、同一个箭头），只是这颗点了关掉整层，不下去别的页。
// 手机上是整屏：先是目录，点进一项是那一页，左上角返回目录；在目录上返回就是关掉。
//
// 桌面版 macOS 的红黄绿三颗是系统画在页面**上面**的：这一层整屏盖住了为它们让位的
// app 壳顶栏，所以自己也要让（`--window-buttons-inset`，style.css），不然 ← 正好在
// 三颗底下。
//
// 这一层不是弹窗：它有自己的地址，每一项是一条路由，刷新、分享链接都照旧。关掉去
// 哪由用这个外框的那一级决定（lib/settingsReturn），这里只发 `close`。
//
// Esc 关掉，但页面里开着的菜单或对话框先吃掉这一下：确认框上按 Esc 是取消确认，不
// 是连设置一起关。
import type { NavTarget } from '@/lib/navTarget'

import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useDisplay } from 'vuetify'

import { useFocusReturn } from '@/composables/useFocusReturn'

import BaseButton from '@/components/base/BaseButton.vue'
import BaseEmptyState from '@/components/base/BaseEmptyState.vue'
import NavLink from '@/components/common/NavLink.vue'
import { animateWithTokens, useFadeOutOnUnmount } from '@/components/motion/tokenAnimation'
import { t } from '@/i18n'

export interface SettingsItem {
  key: string
  label: string
  to: NavTarget
  icon?: string
  /** 不可撤回的那一项（归档项目）：红字，排在最后。 */
  danger?: boolean
}

export interface SettingsGroup {
  key: string
  title?: string
  items: SettingsItem[]
}

const props = defineProps<{
  /** 这一层是什么（「个人设置」），读屏读它，手机顶栏在目录上写它。 */
  label: string
  groups: SettingsGroup[]
  /** 当前那一项的 key；手机上停在目录时为空。 */
  active: string | null
  /** 手机上从某一页回目录去哪。 */
  indexTo: NavTarget
  closeLabel: string
  /** 关闭按钮悬停时的说明，带上 Esc：键盘提示只放这里，不画在屏幕上。 */
  closeTitle: string
  backLabel: string
}>()

const emit = defineEmits<{ close: [] }>()

defineSlots<{
  /** 目录上方：这是谁的设置。 */
  head?: () => unknown
  default?: () => unknown
}>()

const { mdAndUp } = useDisplay()

const activeItem = computed(() => {
  for (const group of props.groups) {
    const item = group.items.find((i) => i.key === props.active)
    if (item) return item
  }
  return null
})

// 目录里按名字找（同 VS Code 设置的搜索框）：只筛这一层的目录，组里一项都不剩就整组不画。
const search = ref('')
const shownGroups = computed<SettingsGroup[]>(() => {
  const needle = search.value.trim().toLocaleLowerCase()
  if (!needle) return props.groups
  return props.groups
    .map((group) => ({ ...group, items: group.items.filter((i) => i.label.toLocaleLowerCase().includes(needle)) }))
    .filter((group) => group.items.length)
})

/** 搜索框里有字时 Esc 先清掉字，不关掉整层（这一层的 Esc 看 defaultPrevented）。 */
function clearSearch(event: KeyboardEvent) {
  if (!search.value) return
  event.preventDefault()
  search.value = ''
}

/** 手机上没选中哪一项就是停在目录。 */
const showIndex = computed(() => !mdAndUp.value && !activeItem.value)

const layer = ref<HTMLElement | null>(null)

// 桌面上换一项：目录不动，右边这一页淡入（docs/design-system.md §10.7 的平级换页）。
const content = ref<HTMLElement | null>(null)
watch(
  () => props.active,
  () => {
    if (mdAndUp.value) animateWithTokens(content.value, [{ opacity: 0 }, { opacity: 1 }], '--dur-quick', '--ease-out')
  },
  { flush: 'post' }
)

function onKeydown(event: KeyboardEvent) {
  if (event.key !== 'Escape' || event.defaultPrevented) return
  if (document.querySelector('.v-overlay--active')) return
  // 处理了就 preventDefault：别的 window 监听（Esc 栈）看到已消费，不会再关第二层。
  event.preventDefault()
  // 目录搜索还有字：这一下先清字（焦点不在搜索框里也一样，比如已经 Tab 到了某一项上）。
  if (search.value) {
    search.value = ''
    return
  }
  emit('close')
}

// 盖住的那一层（整个应用）读屏读不到、Tab 也走不进去；焦点落进这一层。
let appRoot: HTMLElement | null = null
onMounted(() => {
  window.addEventListener('keydown', onKeydown)
  appRoot = document.getElementById('app')
  appRoot?.setAttribute('inert', '')
  layer.value?.focus()
})
onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKeydown)
  appRoot?.removeAttribute('inert')
})
// 关掉时这一层随路由一起卸载：淡出，不是一下没了。
useFadeOutOnUnmount(() => layer.value, '.so__side, .so__main, .so__phone')

// 关掉（这一层卸载）时把焦点还回打开设置的那一处。放在最后注册：它的 onBeforeUnmount
// 要在上面摘掉 inert 之后才跑，焦点才落得回被盖住的那一层里。
useFocusReturn(ref(true))
</script>

<template>
  <Teleport to="body">
    <Transition name="m-fade" appear>
      <div ref="layer" class="so" role="dialog" aria-modal="true" :aria-label="label" tabindex="-1">
        <template v-if="mdAndUp">
          <div class="so__side">
            <nav class="so__nav" :aria-label="label">
              <slot name="head" />
              <!-- Search the settings index by item name (like VS Code settings); groups with no match hide. -->
              <label class="so__search">
                <v-icon icon="mdi-magnify" size="16" aria-hidden="true" />
                <input
                  v-model="search"
                  type="search"
                  autocomplete="off"
                  :placeholder="t('global.settingsSearch.placeholder')"
                  :aria-label="t('global.settingsSearch.label')"
                  @keydown.esc="clearSearch"
                />
              </label>
              <BaseEmptyState
                v-if="!shownGroups.length"
                size="inline"
                class="so__search-none"
                :title="t('global.settingsSearch.none', { text: search.trim() })"
              />
              <div v-for="group in shownGroups" :key="group.key" class="so__group">
                <div v-if="group.title" class="so__group-title">{{ group.title }}</div>
                <NavLink
                  v-for="item in group.items"
                  :key="item.key"
                  :to="item.to"
                  replace
                  class="so__item"
                  :class="{ 'so__item--active': item.key === active, 'so__item--danger': item.danger }"
                  :aria-current="item.key === active ? 'page' : undefined"
                >
                  <v-icon v-if="item.icon" :icon="item.icon" size="16" class="so__icon" />
                  {{ item.label }}
                </NavLink>
              </div>
            </nav>
          </div>
          <BaseButton
            class="so__close"
            icon="mdi-arrow-left"
            kind="ghost"
            size="sm"
            :aria-label="closeLabel"
            :title="closeTitle"
            @click="emit('close')"
          />
          <main class="so__main">
            <div ref="content" class="so__content">
              <slot />
            </div>
          </main>
        </template>

        <template v-else>
          <header class="so__bar">
            <button
              v-if="showIndex"
              type="button"
              class="so__back pressable pressable--icon"
              :aria-label="closeLabel"
              @click="emit('close')"
            >
              <v-icon icon="mdi-chevron-left" size="24" />
            </button>
            <NavLink v-else :to="indexTo" replace class="so__back pressable pressable--icon" :aria-label="backLabel">
              <v-icon icon="mdi-chevron-left" size="24" />
            </NavLink>
            <span class="so__bar-title">{{ showIndex ? label : activeItem?.label }}</span>
          </header>
          <div class="so__phone">
            <Transition :name="showIndex ? 'so-back' : 'so-deeper'">
              <nav v-if="showIndex" key="index" class="so__index" :aria-label="label">
                <slot name="head" />
                <!-- Search the settings index by item name (like VS Code settings); groups with no match hide. -->
                <label class="so__search">
                  <v-icon icon="mdi-magnify" size="16" aria-hidden="true" />
                  <input
                    v-model="search"
                    type="search"
                    autocomplete="off"
                    :placeholder="t('global.settingsSearch.placeholder')"
                    :aria-label="t('global.settingsSearch.label')"
                    @keydown.esc="clearSearch"
                  />
                </label>
                <BaseEmptyState
                  v-if="!shownGroups.length"
                  size="inline"
                  class="so__search-none"
                  :title="t('global.settingsSearch.none', { text: search.trim() })"
                />
                <div v-for="group in shownGroups" :key="group.key" class="so__group">
                  <div v-if="group.title" class="so__group-title">{{ group.title }}</div>
                  <div class="so__index-card">
                    <NavLink
                      v-for="item in group.items"
                      :key="item.key"
                      :to="item.to"
                      replace
                      class="so__index-row"
                      :class="{ 'so__item--danger': item.danger }"
                    >
                      <span>{{ item.label }}</span>
                      <v-icon icon="mdi-chevron-right" size="18" class="so__chevron" />
                    </NavLink>
                  </div>
                </div>
              </nav>
              <div v-else key="page" class="so__content">
                <slot />
              </div>
            </Transition>
          </div>
        </template>
      </div>
    </Transition>
  </Teleport>
</template>

<style scoped>
.so {
  position: fixed;
  inset: 0;
  /* One below Vuetify's overlays (2000), not equal: menus and dialogs opened in
     here live in body > .v-overlay-container, which page-load tooltips create
     before this layer mounts, so on a tie this layer paints over every one of
     them and a dropdown opens invisible. */
  z-index: var(--z-overlay-below-vuetify);
  display: flex;
  background: var(--surface);
}

.so:focus {
  outline: none;
}

/* 手机上点进一项从右边进来，返回目录从左边进来；只有新来的那一页动（§10.7）。 */
.so-deeper-enter-active,
.so-back-enter-active {
  transition:
    opacity var(--dur-base) var(--ease-out),
    transform var(--dur-base) var(--ease-out);
}

.so-deeper-enter-from,
.so-back-enter-from {
  opacity: 0;
}

.so-deeper-enter-from {
  transform: translateX(24px);
}

.so-back-enter-from {
  transform: translateX(-24px);
}

.so__phone > .so-deeper-leave-active,
.so__phone > .so-back-leave-active {
  display: none;
}

/* 桌面：目录灰栏钉在窗口左缘、定宽 264（目录 216 + 两侧内距各 24），不随窗口变宽；
   内容列（border-box 720，内距已含在内）在「窗口减目录」剩下的地方居中（见 .so__content）。
   于是目录与内容之间的留白 = 内容列右侧留白 = (窗口 − 984) / 2，天然对称。
   和 app 壳是同一条规则：左轨（LeftAppRail，64）钉窗口左缘，页面内容在主区居中。
   以前灰栏随窗口长到 440、内容列贴着灰栏靠左，1920 宽时右边空出一大片；后来改成
   「目录 + 内容列」一组居中，又让目录和内容之间隔出 500 多 px，两边看着不是一页。 */
.so__side {
  display: flex;
  flex: 0 0 auto;
  width: 264px;
  padding: 48px 24px 24px;
  overflow-y: auto;
  border-right: 1px solid var(--line);
  background: var(--canvas);
}

.so__nav {
  display: flex;
  flex-direction: column;
  gap: 20px;
  width: 216px;
}

.so__group {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.so__group-title {
  padding: 0 10px 6px;
  color: var(--faint);
  font-size: 12px;
  font-weight: 600;
  line-height: var(--lh-12);
}

.so__item {
  display: flex;
  gap: 8px;
  align-items: center;
  min-height: 36px;
  padding: 0 10px;
  border-radius: var(--radius-md);
  color: var(--text);
  font-size: 14px;
  line-height: var(--lh-14);
  text-decoration: none;
  transition: background-color var(--dur-quick) var(--ease-standard);
}

.so__item:hover {
  background: var(--fill-2);
}

.so__item:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: -2px;
}

.so__item--active,
.so__item--active:hover {
  background: var(--line-2);
  color: var(--ink);
  font-weight: 600;
}

.so__item--danger {
  color: var(--danger-ink);
}

.so__icon {
  color: var(--faint);
}

.so__main {
  flex: 1 1 800px;
  min-width: 0;
  overflow-y: auto;
  /* 有滚动条时内容列仍居中：槽位常驻，不随滚动条出现/消失而左右跳一格，和项目页一致。 */
  scrollbar-gutter: stable;
}

/* 设置各页共用的一条内容列：最宽 720、四边内距统一 24，正好容下一行设置（672 卡片宽，
   见 settings-card.css）。各页自己不再设宽度和水平内距，都交给这一条。在「窗口减目录」
   剩下的主区里 margin-inline:auto 居中（和 app 壳页面内容一样）；剩余宽度不够 720 时
   先收窄，两侧各留 24。 */
.so__content {
  max-width: 720px;
  margin-inline: auto;
  padding: 24px;
}

/* 关掉这一颗落在灰栏顶上那条空当里：灰栏的内距上是 48（`.so__side` 的 padding-top），
   正好是 app 壳顶栏那一条，按钮在这里竖向居中、左缘对着灰栏的内容内距 24。长什么样交给
   `BaseButton`（ghost + sm），和顶栏那颗返回同一款。它绝对定位在 `.so` 上（这一层整屏不
   动），所以右边的目录和内容怎么滚它都不动；抬一层 z-index，免得被后面画的兄弟盖住。

   竖向居中要算渲染出来的盒子，不是 `sm` 名义上的 28：图标按钮的尺寸是
   `--v-btn-height + 12`（vuetify 的 VBtn.css），sm 的 28 落到这里是 40 高。所以
   (48 - 40) / 2 = 4，按钮占 4..44，正好待在 48 那条空当里、碰不到下面的目录。
   `e2e/tests/layout-invariants.spec.ts` 量的就是这件事（底边 <= 目录顶 + 1）。 */
.so__close {
  position: absolute;
  top: calc((48px - 40px) / 2);
  /* 桌面版 macOS 把三颗窗口按钮画在页面左上角（见 style.css 的 --window-buttons-inset）：
     这一层整屏盖住了为它们让位的壳顶栏，所以自己让。别处那个值恒为 0，max() 取的就是 24。 */
  left: max(24px, var(--window-buttons-inset));
  z-index: var(--z-raised);
}

/* 手机：整屏，一条顶栏加下面会滚的一块。 */
.so__bar {
  position: absolute;
  top: 0;
  right: 0;
  left: 0;
  display: flex;
  gap: 4px;
  align-items: center;
  /* 手机上这层整屏铺开：这条栏钻进刘海，← 和标题会被状态栏压住。让出顶部安全区，
     栏自己长高那一截（`.so__phone` 跟着往下让同一截）。桌面上 `env()` 是 0。 */
  height: calc(52px + env(safe-area-inset-top, 0px));
  padding: env(safe-area-inset-top, 0px) 8px 0;
  /* 桌面版 macOS 里那条 ← 也要让开三颗窗口按钮；别处是 8px，等于原来的左内距。 */
  padding-inline-start: max(8px, var(--window-buttons-inset));
  border-bottom: 1px solid var(--line);
  background: var(--canvas);
}

.so__back {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 44px;
  height: 44px;
  border: 0;
  border-radius: var(--radius-md);
  background: none;
  color: var(--ink);
  text-decoration: none;
  cursor: pointer;
}

.so__bar-title {
  color: var(--ink);
  font-size: 15px;
  font-weight: 600;
  line-height: var(--lh-15);
}

.so__phone {
  position: absolute;
  inset: calc(52px + env(safe-area-inset-top, 0px)) 0 0;
  overflow: hidden auto;
}

.so__index {
  display: flex;
  flex-direction: column;
  gap: 20px;
  min-height: 100%;
  /* 目录页自己铺到底：末尾几条不会被 Home 横杠压住。 */
  padding: 16px 16px calc(16px + env(safe-area-inset-bottom, 0px));
  box-sizing: border-box;
  background: var(--canvas);
}

.so__index .so__group-title {
  padding: 0 4px 6px;
}

.so__index-card {
  overflow: hidden;
  border: 1px solid var(--line);
  border-radius: var(--radius-lg);
  background: var(--surface);
}

.so__index-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  min-height: 48px;
  padding: 0 12px 0 16px;
  color: var(--ink);
  font-size: 15px;
  line-height: var(--lh-15);
  text-decoration: none;
  transition: background-color var(--dur-quick) var(--ease-standard);
}

.so__index-row:active {
  background: var(--fill);
}

.so__index-row + .so__index-row {
  border-top: 1px solid var(--line);
}

.so__chevron {
  color: var(--faint);
}

/* 手机外壳（窄于 960，和 mdAndUp 同一条线）：进到某一页时内容列照旧最宽 720 居中，
   水平内距由这一层给，页面自己只留竖向的。平板 768–959 因此不再贴着左边。
   居中沿用上面那条 margin-inline:auto，这里只改水平内距。 */
@media (max-width: 959.98px) {
  .so__content {
    /* 底部让出安全区，最后一行设置不会被 Home 横杠压住。 */
    padding: 0 16px env(safe-area-inset-bottom, 0px);
  }
}

/* 触屏上手指点得中（docs/design-system.md §4、§10.1）：目录项从 36px 提到 44px。
   关闭按钮那颗是 `BaseButton`，44×44 的触点它自己带（见 BaseButton 的 pointer: coarse）。 */
@media (pointer: coarse) {
  .so__item {
    min-height: 44px;
  }
}

.so__search {
  display: flex;
  gap: 6px;
  align-items: center;
  margin: 0 8px 12px;
  padding: 6px 10px;
  border: 1px solid var(--line-2);
  border-radius: var(--radius-md);
  color: var(--muted);
}

.so__search:focus-within {
  border-color: var(--focus-ring);
}

.so__search input {
  flex: 1 1 auto;
  min-width: 0;
  border: 0;
  outline: none;
  background: none;
  color: var(--ink);
  font: inherit;
  font-size: 13px;
}

.so__search-none {
  padding: 4px 12px;
}
</style>
