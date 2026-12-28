<script setup lang="ts">
// 「全部频道」这一页（`/projects/:projectId/channels`）：取项目的频道列表，加入、退出、
// 新建交给工作区 store，画法在 `ChannelBrowseView`。
import type { ChannelEntry } from '@/types/channelDirectory'

import { computed, ref, watch } from 'vue'
import { useRouter } from 'vue-router'

import ChannelBrowseView from './ChannelBrowseView.vue'

import { listChannels } from '@/api/channels'
import { archiveTopic, leaveChannel } from '@/commands/topicActions'
import { myHandle } from '@/me'
import { keys } from '@/query/keys'
import { fromSnapshot } from '@/query/snapshot'
import { useWorkspaceStore } from '@/stores/workspace'

const props = defineProps<{ projectId: string }>()
const store = useWorkspaceStore()
const router = useRouter()

const channels = ref<ChannelEntry[]>([])
const loading = ref(false)
const error = ref<string | null>(null)
const busyId = ref<string | null>(null)
const creating = ref(false)
const creatingOpen = ref(false)

async function load(fresh = false) {
  const pid = props.projectId
  loading.value = true
  error.value = null
  try {
    const read = () => listChannels(pid)
    const res = fresh ? await read() : await fromSnapshot(keys.projectChannels(pid), read)
    if (props.projectId !== pid) return
    channels.value = res.items
  } catch (e) {
    if (props.projectId !== pid) return
    error.value = e instanceof Error ? e.message : String(e)
  } finally {
    if (props.projectId === pid) loading.value = false
  }
}

watch(
  () => props.projectId,
  () => void load(),
  { immediate: true }
)

const canCreate = computed(() => !store.isExternal(myHandle()))

function open(id: string) {
  void router.push({ name: 'workspace-topic', params: { projectId: props.projectId, topicId: id } })
}

/** 对一行做一件事：做着的时候那一行是忙的。 */
async function act(id: string, run: (channel: { id: string; project_id: string } & ChannelEntry) => Promise<unknown>) {
  const channel = channels.value.find((c) => c.id === id)
  if (!channel) return
  busyId.value = id
  try {
    await run({ ...channel, project_id: props.projectId })
  } finally {
    busyId.value = null
  }
}
const reload = () => void load(true)

const join = (id: string) => act(id, async () => (await store.setJoined(id, true)) && reload())
const leave = (id: string) => act(id, (channel) => leaveChannel(channel, router, reload))
const archive = (id: string) => act(id, (channel) => archiveTopic(channel, router, reload))
const unarchive = (id: string) => act(id, async () => (await store.unarchive(id)) && reload())

async function create(channel: { title: string; description: string; membersOnly: boolean }) {
  creating.value = true
  try {
    const topic = await store.create(channel.title, channel.description, channel.membersOnly)
    if (!topic) return
    creatingOpen.value = false
    open(topic.id)
  } finally {
    creating.value = false
  }
}
</script>

<template>
  <ChannelBrowseView
    v-model:creating-open="creatingOpen"
    :channels="channels"
    :loading="loading"
    :error="error"
    :busy-id="busyId"
    :creating="creating"
    :can-create="canCreate"
    @open="open"
    @join="join"
    @leave="leave"
    @archive="archive"
    @unarchive="unarchive"
    @create="create"
    @retry="load(true)"
  />
</template>
