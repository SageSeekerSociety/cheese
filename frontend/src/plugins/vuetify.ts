/**
 * plugins/vuetify.ts
 *
 * Vuetify setup for CheeseX 知是. Theme colors mirror the design tokens in
 * src/style.css — `light` mirrors `:root`, `dark` mirrors
 * `:root[data-theme='dark']` — so hand-rolled CSS and components agree in
 * either theme. Two pipes, one palette: docs/design-system.md is the source of
 * truth for the values and for which token means what.
 *
 * THE ONE PRINCIPLE: ~95% neutral. `primary` is amber (#F57F17) but is reserved
 * for the main action of an area, unread markers, the active nav indicator, and
 * the brand mark — never avatars, status chips, icons, or selected-row fills.
 * Component defaults below stay neutral; amber is opted into explicitly where it
 * belongs.
 *
 * Framework documentation: https://vuetifyjs.com
 */

import '@mdi/font/css/materialdesignicons.css'

import 'vuetify/styles'

import type { VuetifyOptions } from 'vuetify'

import { createVuetify } from 'vuetify'
import { aliases, mdi } from 'vuetify/iconsets/mdi'
import { en, zhHans } from 'vuetify/locale'

import { resolveInitialTheme } from '@/theme'

export const vuetifyOptions: VuetifyOptions = {
  // Vuetify 自带一批它自己的文案 —— 数据表的「No data available」、分页的
  // 「Items per page:」、文件选择器的按钮、一堆 aria-label。不声明语言的话它们
  // 全是英文，混在中文界面里，而且这些字符串一个都不在本仓库里，搜不到、改不动。
  // 声明一次，整套组件库跟着说中文。
  locale: {
    locale: 'zhHans',
    fallback: 'zhHans',
    messages: { en, zhHans },
  },
  theme: {
    // Which theme to boot with is resolved from the persisted preference (or
    // the OS, when the user has never chosen) — the SAME logic the inline boot
    // script in index.html already ran to stamp `<html data-theme>`. Hardcoding
    // 'light' here would leave Vuetify's components light for one frame on top
    // of an already-dark page. src/theme.ts owns the runtime switching.
    defaultTheme: resolveInitialTheme(),
    themes: {
      light: {
        colors: {
          // Accent (amber) — primary actions only.
          primary: '#F57F17',
          // Neutral surfaces / text mapped to the token ramp.
          secondary: '#5A5E66', // --muted (neutral, NOT sky blue)
          background: '#F7F8FA', // --canvas
          surface: '#FFFFFF', // --surface
          'surface-light': '#F4F5F7', // --fill
          'surface-bright': '#FFFFFF',
          'surface-variant': '#EEEFF1', // --fill-2
          'on-surface-variant': '#5A5E66',
          'page-background': '#F7F8FA',
          // Status — real status only.
          success: '#1F9D55', // --ok (also the green merge button)
          warning: '#E8901C', // --warn
          error: '#DC2626', // --danger
          info: '#5A5E66',
          // Neutral ink for text.
          'on-surface': '#36383C', // --text
          'on-background': '#36383C',
          // Brand glow. These two were REFERENCED by styles/common.scss
          // (`rgba(var(--v-theme-logo-secondary), .08)`) but never defined, and
          // because `background` is a shorthand, one invalid layer voided the
          // whole declaration — so the header's three-layer warm gradient and
          // its 12s flow animation rendered nothing at all. Defining them here
          // is what makes .header-corner-glow-flow visible.
          'logo-primary': '#F9B233',
          'logo-secondary': '#E85D2C',
        },
        variables: {
          'border-color': '#36383C',
          'border-opacity': 0.09, // ≈ --line on white
          'high-emphasis-opacity': 0.92,
          'medium-emphasis-opacity': 0.62,
          'theme-on-surface': '#36383C',
        },
      },
      // Mirrors the `:root[data-theme='dark']` block in src/style.css. When you
      // change a value there, change it here — these are the same design token
      // reaching components through a second pipe, not an independent palette.
      dark: {
        dark: true,
        colors: {
          primary: '#FFA733', // --accent (lightened: #F57F17 is 3.1:1 here)
          secondary: '#AEB4BD', // --muted
          background: '#141517', // --canvas
          surface: '#1B1D20', // --surface
          'surface-light': '#212429', // --fill
          'surface-bright': '#282C31', // --fill-2 (brighter than surface, not white)
          'surface-variant': '#282C31', // --fill-2
          'on-surface-variant': '#AEB4BD',
          'page-background': '#141517',
          success: '#3FBF7F', // --ok
          warning: '#F0A94A', // --warn
          error: '#F0625C', // --danger
          info: '#AEB4BD',
          'on-surface': '#D3D6DB', // --text
          'on-background': '#D3D6DB',
          'logo-primary': '#F9B233',
          'logo-secondary': '#E85D2C',
        },
        variables: {
          // Borders are drawn as rgba(border-color, border-opacity), so on dark
          // the colour has to flip to the light end of the ramp — reusing the
          // light theme's #36383C would paint hairlines DARKER than the surface
          // and they would vanish. 0.08 reproduces --line (#2B2E33) on
          // --surface (#1B1D20).
          'border-color': '#F3F4F6',
          'border-opacity': 0.08,
          'high-emphasis-opacity': 0.92,
          // Slightly higher than light's 0.62: the same opacity reads fainter
          // against a dark background than a light one.
          'medium-emphasis-opacity': 0.68,
          'theme-on-surface': '#D3D6DB',
        },
      },
    },
  },
  icons: {
    defaultSet: 'mdi',
    aliases,
    sets: { mdi },
  },
  // Defaults aligned to tokens: 8px-grid radii, no shouty uppercase, hairline
  // borders, NO card shadows. Shadows are reserved for menus/dialogs/drawers.
  defaults: {
    // Pressing is answered by a small scale (style.css, `.v-btn:active`), one answer for every
    // button. Material's ripple would be a second one, and it outlives the press by 300ms.
    global: { ripple: false },
    VBtn: {
      // radius 8 (controls), weight 500, no uppercase, no shadow.
      rounded: 'lg',
      flat: true,
      class: 'text-none',
      style: 'letter-spacing:0;font-weight:500;',
    },
    VCard: {
      // radius 12 (cards), border-only, no elevation.
      rounded: 'xl',
      flat: true,
      border: 'thin',
    },
    VSheet: { rounded: 'lg' },
    // The four field components deliberately do NOT default `hideDetails`, and
    // this is load-bearing rather than an omission. An outlined field's floating
    // label sits ON its own top border, so it needs clearance above that border
    // — and `.v-input` carries no margin of its own (vuetify/lib/components/
    // VInput/VInput.sass: it is a bare `display: grid`). Every pixel between two
    // stacked fields comes from the `.v-input__details` row underneath the upper
    // one. `hideDetails: 'auto'` drops that row whenever a field happens to have
    // no hint, error or counter, which is most fields — so two plain fields stack
    // flush and the lower one's label lands on the upper one's bottom border.
    // That shipped: stacked selects in the AI-teammate dialog sat on the border
    // of the field above them.
    // Compact call sites (toolbar search, inline filters, chat composer) say
    // `hide-details` explicitly and are unaffected — 66 of the 149 fields in the
    // tree already do, which is why the default was never the thing holding them
    // tight. Set it per instance, never here.
    VTextField: {
      variant: 'outlined',
      density: 'comfortable',
      rounded: 'lg',
      color: 'primary',
    },
    VTextarea: {
      variant: 'outlined',
      density: 'comfortable',
      rounded: 'lg',
      color: 'primary',
      autoGrow: true,
    },
    // `itemColor` is the colour of the SELECTED row in the dropdown. Left unset it
    // falls back to `color` (primary), and the chosen option rendered as an amber
    // row — design-system §1.6 keeps amber off selected rows. Neutral here; the
    // row's grey fill and weight come from the menu rules in style.css.
    VSelect: {
      variant: 'outlined',
      density: 'comfortable',
      rounded: 'lg',
      color: 'primary',
      itemColor: 'on-surface',
      transition: 'm-pop',
    },
    VAutocomplete: {
      variant: 'outlined',
      density: 'comfortable',
      rounded: 'lg',
      color: 'primary',
      itemColor: 'on-surface',
      transition: 'm-pop',
    },
    VCombobox: { itemColor: 'on-surface', transition: 'm-pop' },
    // VCheckbox keeps it: a checkbox's label sits beside the box, not on a
    // border, so there is no collision to fix here — only 28px to lose.
    VCheckbox: { density: 'compact', hideDetails: 'auto', color: 'primary' },
    // Chips default neutral: 6px radius, small. Color opted in per-instance.
    VChip: { rounded: 'sm', size: 'small', label: true },
    VList: { density: 'comfortable' },
    VListItem: { rounded: 'lg' },
    VAlert: { variant: 'tonal', rounded: 'lg', border: 'start' },
    // The floating shell (surface, --line-2 hairline, 12px radius, --shadow-2)
    // is drawn once on the overlay in style.css, so a bare <v-menu> is already
    // right. Here: 4px off its activator instead of touching it, and a v-card
    // placed in a menu drops its own card border so there is one edge, not two.
    // (VMenu has no `rounded` prop — the old `rounded: 'lg'` did nothing.)
    // `m-pop` / `m-dialog` are the shared floating-layer motions (styles/motion.css). Vuetify's own
    // default grows the panel out of the activator's exact box, stretching its text on the way.
    VMenu: { offset: 4, transition: 'm-pop', VCard: { border: false } },
    VDialog: { rounded: 'xl', transition: 'm-dialog' },
    VTooltip: { location: 'top' },
    VTable: { density: 'comfortable' },
    VDataTable: { density: 'comfortable' },
    VAvatar: { rounded: 'lg' },
    VToolbar: { color: 'surface' },
  },
}

export default createVuetify(vuetifyOptions)
