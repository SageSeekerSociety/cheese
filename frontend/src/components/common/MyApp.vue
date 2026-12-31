<template>
  <v-defaults-provider :defaults="{ VBtn: { variant: 'flat' }, VCard: { flat: true } }">
    <v-app :class="{ 'bg-page-background': pageBackground }">
      <!-- On <body>, not in #app: the settings layer makes #app inert, and a notice's
           「undo」 has to stay clickable there. -->
      <Teleport to="body"><v-sonner position="top-center" /></Teleport>
      <slot></slot>
      <dialog-container />
    </v-app>
  </v-defaults-provider>
</template>

<script lang="ts" setup>
import { defineAsyncComponent } from 'vue'
import { VSonner } from 'vuetify-sonner'

const DialogContainer = defineAsyncComponent(() => import('./DialogContainer.vue'))

const { pageBackground = true } = defineProps<{
  pageBackground?: boolean
}>()
</script>
