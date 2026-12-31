<script setup lang="ts">
// 输入框里待发的一个附件。
//
// 左边那个记号说它是什么（图片的缩略图、文档的首页、其余类型的图标、还在上传时
// 的进度环、上传失败时的警示），右边写着文件名：名字必须一直在，否则上传中那一格
// 只是一个圈，说不出是哪个文件。五种状态占同一个记号格，上传完成那一刻标签不跳。
import type { PendingAttachment } from '../../lib/attachments'

import { computed } from 'vue'

import { fileIcon, hasPagePreview, videoMimeOf } from '../../lib/fileKind'
import AttachmentDocThumb from '../AttachmentDocThumb.vue'
import AttachmentImage from '../AttachmentImage.vue'

import ComposerChip from './ComposerChip.vue'

import { t } from '@/i18n'

const props = defineProps<{
  topicId: string | null
  attachment: PendingAttachment
}>()
const emit = defineEmits<{ (e: 'remove'): void; (e: 'retry'): void }>()

// 上传中那一格还没有工作区路径，名字只有它自己记着的那一份。
const name = computed(() => props.attachment.name ?? props.attachment.path.split('/').pop() ?? '')
const isImage = computed(() => props.attachment.mime.startsWith('image/'))
const icon = computed(() =>
  videoMimeOf(name.value, props.attachment.mime) ? 'mdi-video-outline' : fileIcon(name.value)
)
// 按后缀问，不按 mime：平台那个转换服务也是照后缀决定转不转的，两边用同一个判据。
const isDocument = computed(() => hasPagePreview(name.value))
// 上传失败：这一枚留在待发条里，记号换成警示、多一颗重试。File 还在手里（见
// PendingAttachment），按重试就是把同一份再传一次。
const failed = computed(() => !!props.attachment.error)
// 上传进度，整数百分比。服务器还没给总量（或还没来第一个事件）时是 null：那时
// 只能转圈，报一个数反而是在编。
const percent = computed(() =>
  typeof props.attachment.progress === 'number' ? Math.round(props.attachment.progress * 100) : null
)
</script>

<template>
  <ComposerChip
    :label="name"
    :remove-label="t('work.room.composer.removeAttachment', { name })"
    :failed="failed"
    :reason="failed ? attachment.reason : undefined"
    :retry-label="failed ? t('work.room.attachments.retry', { name }) : undefined"
    @remove="emit('remove')"
    @retry="emit('retry')"
  >
    <template #face>
      <!-- The image and document components are their own face box (they hold it
           through loading, success and failure); the rest have no component, so
           the face is drawn here. The moment an upload lands, the spinner swaps
           in place for a thumbnail or an icon: the old fades out, the new fades in. -->
      <Transition name="face" mode="out-in">
        <AttachmentImage
          v-if="!failed && !attachment.uploading && isImage"
          thumb
          :topic-id="topicId"
          :path="attachment.path"
        />
        <AttachmentDocThumb
          v-else-if="!failed && !attachment.uploading && isDocument"
          :topic-id="topicId"
          :path="attachment.path"
          :icon-size="14"
        />
        <span
          v-else
          :key="failed ? 'error' : attachment.uploading ? 'uploading' : 'done'"
          class="att-face"
          :class="{ 'att-face--error': failed }"
        >
          <v-icon v-if="failed" size="14">mdi-alert-circle-outline</v-icon>
          <!-- Determinate once the server told us a total; a spinner until then. -->
          <v-progress-circular
            v-else-if="attachment.uploading"
            :indeterminate="percent === null"
            :model-value="percent ?? 0"
            size="12"
            width="1.5"
          />
          <v-icon v-else size="14">{{ icon }}</v-icon>
        </span>
      </Transition>
    </template>
  </ComposerChip>
</template>

<style scoped>
/* 失败那一格：记号用危险色（§1 记号色，不是文字色），名字的墨色由标签自己改。 */
.att-face--error {
  color: var(--danger);
}
.face-enter-active {
  transition:
    opacity var(--dur-base) var(--ease-out),
    transform var(--dur-base) var(--ease-out);
}
.face-leave-active {
  transition: opacity var(--dur-quick) var(--ease-in);
}
.face-enter-from {
  opacity: 0;
  transform: scale(0.8);
}
.face-leave-to {
  opacity: 0;
}
</style>
