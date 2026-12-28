// 改了没存就离开：先问一句。选留下就留在原页，选放弃才走；没改过不问，登录过期不拦。
import { defineComponent, h, ref } from 'vue'
import { createMemoryHistory, createRouter, RouterView } from 'vue-router'
import { render } from '@testing-library/vue'
import { beforeEach, expect, it, vi } from 'vitest'

import { useUnsavedChanges } from '@/composables/useUnsavedChanges'

import { installUnsavedGuard } from './unsavedChanges'

const dirty = ref(false)
const ask = vi.fn<() => Promise<boolean>>()
const Form = defineComponent({
  setup() {
    useUnsavedChanges(() => dirty.value)
    return () => h('form')
  },
})
const Blank = { render: () => h('p') }

async function open() {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/settings', component: Form },
      { path: '/projects/:id', component: Form },
      { path: '/other', component: Blank },
      { path: '/signin', name: 'SignIn', component: Blank },
    ],
  })
  installUnsavedGuard(router, ask, (name) => name === 'SignIn')
  router.beforeEach((to) => (to.path === '/projects/long-id' ? '/projects/short' : undefined))
  await router.push('/settings')
  render(RouterView, { global: { plugins: [router] } })
  await router.isReady()
  return router
}

beforeEach(() => {
  dirty.value = false
  ask.mockReset()
})

it('stays when the person keeps the changes, leaves when they give them up', async () => {
  const router = await open()
  dirty.value = true
  ask.mockResolvedValueOnce(false)
  await router.push('/other')
  expect(router.currentRoute.value.path).toBe('/settings')

  ask.mockResolvedValueOnce(true)
  await router.push('/other')
  expect(router.currentRoute.value.path).toBe('/other')
})

it('asks again about the next project, whose settings are the same page', async () => {
  const router = await open()
  await router.push('/projects/a')
  dirty.value = true
  ask.mockResolvedValue(true)
  await router.push('/projects/b')
  await router.push('/other')
  expect(ask).toHaveBeenCalledTimes(2)
})

it('asks once about one departure, even when its address is rewritten on the way', async () => {
  const router = await open()
  dirty.value = true
  ask.mockResolvedValue(true)
  await router.push('/projects/long-id')
  expect(router.currentRoute.value.path).toBe('/projects/short')
  expect(ask).toHaveBeenCalledTimes(1)
})

it('does not ask when nothing changed, nor on the way to signing in again', async () => {
  const router = await open()
  await router.push('/other')
  await router.push('/settings')
  dirty.value = true
  await router.push('/signin')
  expect(router.currentRoute.value.path).toBe('/signin')
  expect(ask).not.toHaveBeenCalled()
})
