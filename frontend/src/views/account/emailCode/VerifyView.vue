<!--
  What the mailed-code sign-in screen shows (emailCode/Verify.vue): the address
  the code went to, the six boxes, and the footer with the resend countdown and
  the way back to sign in.
-->
<template>
  <div v-if="pending">
    <AccountHeading
      :title="t('account.emailCode.codeTitle')"
      :lede="t('account.verifyEmail.sentTo', { email: pending.email })"
    />

    <FoldAlert :text="error" class="mb-6" />

    <v-form @submit.prevent="submit">
      <!-- eslint-disable vuejs-accessibility/no-autofocus -- this page asks for one thing, the code; focus lands in it -->
      <v-otp-input
        :model-value="code"
        autofocus
        length="6"
        type="number"
        class="account-otp"
        :aria-label="t('account.emailCode.codeTitle')"
        @update:model-value="(value: string) => emit('update:code', value)"
        @finish="submit"
      />
      <!-- eslint-enable vuejs-accessibility/no-autofocus -->

      <BaseButton
        block
        kind="primary"
        size="lg"
        type="submit"
        class="account-submit"
        :loading="submitting"
        :disabled="code.length !== 6 || waiting"
      >
        {{ t('account.signIn.submit') }}
      </BaseButton>

      <div class="account-foot account-foot--split">
        <span>
          {{ t('account.verifyEmail.noCode') }}
          <span v-if="resendWait > 0" class="account-foot__wait t-num">
            {{ t('account.verifyEmail.resendIn', { seconds: resendWait }) }}
          </span>
          <Transition v-else name="m-fade" appear>
            <button type="button" class="account-link" :disabled="resending" @click="emit('resend')">
              {{ t('account.verifyEmail.resend') }}
            </button>
          </Transition>
        </span>
        <NavLink :to="backToSignIn" class="account-link account-link--quiet">
          {{ t('account.backToSignIn') }}
        </NavLink>
      </div>
    </v-form>
  </div>
</template>

<script lang="ts" setup>
import AccountHeading from '@/components/account/AccountHeading.vue'
import BaseButton from '@/components/base/BaseButton.vue'
import NavLink from '@/components/common/NavLink.vue'
import FoldAlert from '@/components/motion/FoldAlert.vue'
import { t } from '@/i18n'

defineProps<{
  /** The address a code was sent to; nothing is shown without one. */
  pending: { email: string } | null
  /** The digits entered so far. */
  code: string
  error: string
  submitting: boolean
  /** The server asked to wait before the next attempt. */
  waiting: boolean
  resending: boolean
  /** Seconds before another code may be asked for; 0 for none. */
  resendWait: number
  /** Where the "back to sign in" link goes, already resolved. */
  backToSignIn: string
}>()

const emit = defineEmits<{
  'update:code': [code: string]
  submit: []
  resend: []
}>()

const submit = () => emit('submit')
</script>
