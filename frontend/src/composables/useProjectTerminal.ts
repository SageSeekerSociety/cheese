// One per-person isolated PTY shell inside the project's shared environment (`ProjectEnvironment`).
// Mirrors `useTaskTerminal.ts` and reconnects cleanly when the shared environment is reset.
import type { TaskTerminalHooks, TaskTerminalReason, TaskTerminalState } from './useTaskTerminal'

import { onBeforeUnmount, ref, watch } from 'vue'
import { useEventListener } from '@vueuse/core'

import { useProjectEnvironment } from './useProjectEnvironment'

import { projectTerminalWsUrl } from '@/api'

const RETRY_MS = [500, 1000, 2000, 4000, 8000]
const REASONS: ReadonlySet<string> = new Set(['not_owner', 'unsupported', 'outdated', 'limit'])

export function useProjectTerminal(projectId: () => string, terminalId: () => string, hooks: TaskTerminalHooks) {
  const state = ref<TaskTerminalState>('connecting')
  const reason = ref<TaskTerminalReason | null>(null)
  const connectingSince = ref<number | null>(null)
  const environment = useProjectEnvironment(projectId)
  let socket: WebSocket | null = null
  let timer: ReturnType<typeof setTimeout> | null = null
  let retries = 0
  let stopped = false
  const encoder = new TextEncoder()

  function clearTimer() {
    if (timer) clearTimeout(timer)
    timer = null
  }

  function drop() {
    if (!socket) return
    socket.onclose = null
    socket.onmessage = null
    socket.close()
    socket = null
  }

  async function start() {
    if (stopped) return
    clearTimer()
    reason.value = null
    const now = await environment.check()
    if (stopped) return
    if (now === 'ready') return connect()
    state.value = 'preparing'
    if (now !== 'preparing') await environment.bringUp()
  }

  watch(
    () => environment.state.value,
    (now) => {
      if (now === 'ready' && state.value === 'preparing') connect()
    }
  )

  watch(
    () => environment.resetGeneration.value,
    (gen, prev) => {
      if (prev !== undefined && gen !== prev) {
        retries = 0
        clearTimer()
        drop()
        hooks.reset()
        state.value = 'preparing'
      }
    }
  )

  function retry() {
    retries = 0
    if (state.value === 'preparing') void environment.retry()
    else void start()
  }

  function connect() {
    if (stopped) return
    drop()
    if (state.value !== 'open' && state.value !== 'connecting') connectingSince.value = Date.now()
    state.value = state.value === 'open' ? 'open' : 'connecting'
    const { cols, rows } = hooks.size()
    const ws = new WebSocket(projectTerminalWsUrl(projectId(), terminalId(), cols, rows))
    ws.binaryType = 'arraybuffer'
    socket = ws
    let settled = false
    ws.onmessage = (event: MessageEvent) => {
      if (event.data instanceof ArrayBuffer) {
        const bytes = new Uint8Array(event.data)
        hooks.output(bytes, () => {
          if (socket === ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: 'ack' }))
        })
        return
      }
      let message: {
        type?: string
        ended?: boolean
        reason?: string
        number?: number
        program?: string | null
        name?: string | null
      }
      try {
        message = JSON.parse(String(event.data))
      } catch {
        return
      }
      if (message.type === 'attached') {
        settled = true
        retries = 0
        hooks.reset()
        hooks.named?.({ number: message.number, program: message.program ?? null })
        state.value = message.ended ? 'ended' : 'open'
        resize()
      } else if (message.type === 'program') {
        hooks.named?.({ program: message.name ?? null })
      } else if (message.type === 'exit') {
        state.value = 'ended'
      } else if (message.type === 'refused') {
        settled = true
        void refused(message.reason ?? '')
      }
    }
    ws.onclose = (event: CloseEvent) => {
      if (socket !== ws) return
      socket = null
      if (stopped || state.value === 'refused' || state.value === 'cold' || state.value === 'failed') return
      if (event.code === 1008 || event.code === 4401) {
        state.value = 'failed'
        return
      }
      if (state.value === 'ended' && settled) return
      if (retries >= RETRY_MS.length) {
        state.value = 'failed'
        return
      }
      timer = setTimeout(() => void start(), RETRY_MS[retries++])
    }
  }

  async function refused(said: string) {
    drop()
    if (REASONS.has(said)) {
      reason.value = said as TaskTerminalReason
      state.value = 'refused'
      return
    }
    const now = await environment.check(true)
    if (stopped) return
    state.value = now === 'absent' ? 'cold' : 'failed'
  }

  function type(data: string) {
    if (state.value === 'open' && socket?.readyState === WebSocket.OPEN) socket.send(encoder.encode(data))
  }

  function resize() {
    if (socket?.readyState !== WebSocket.OPEN) return
    socket.send(JSON.stringify({ type: 'resize', ...hooks.size() }))
  }

  useEventListener(window, 'online', () => {
    if (state.value === 'failed' && !reason.value) {
      retries = 0
      void start()
    }
  })

  onBeforeUnmount(() => {
    stopped = true
    clearTimer()
    drop()
  })

  return { state, reason, connectingSince, environment, start, retry, type, resize }
}
