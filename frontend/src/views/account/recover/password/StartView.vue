<!--
  What asking for a password reset shows (Start.vue sends the address): the
  address field with its validation, the way back to signing in, and, once the
  mail is out, the confirmation that replaces the form.
-->
<template>
  <div>
    <!-- Once the mail is out the form has done its job, so it gives way to
         what happens next rather than staying up with a banner over it. -->
    <Transition name="m-swap" mode="out-in">
      <div v-if="sent" key="sent">
        <AccountHeading :title="t('account.recover.sentTitle')" :lede="t('account.recover.sent')" />
        <BaseButton block kind="primary" size="lg" to="/account/signin" class="account-submit">
          {{ t('account.backToSignIn') }}
        </BaseButton>
      </div>

      <div v-else key="form">
        <AccountHeading :title="t('account.recover.title')" :lede="t('account.recover.lede')" />

        <FoldAlert :text="error" class="mb-6" />

        <v-form @submit.prevent="submit">
          <AccountField :label="t('account.recover.email')" input-id="recover-email">
            <v-text-field
              id="recover-email"
              v-model="email"
              autocomplete="email"
              autocapitalize="none"
              autocorrect="off"
              spellcheck="false"
              name="email"
              type="email"
              v-bind="emailProps"
            />
          </AccountField>

          <BaseButton block kind="primary" size="lg" type="submit" class="account-submit" :loading="submitting">
            {{ t('account.recover.submit') }}
          </BaseButton>

          <p class="account-foot">
            {{ t('account.recover.rememberPassword') }}
            <NavLink to="/account/signin" class="account-link">{{ t('account.backToSignIn') }}</NavLink>
          </p>
        </v-form>
      </div>
    </Transition>
  </div>
</template>

<script lang="ts" setup>
import { computed } from 'vue'
import { useForm } from 'vee-validate'
import { z } from 'zod'

import { vuetifyConfig } from '@/utils/form'

import AccountField from '@/components/account/AccountField.vue'
import AccountHeading from '@/components/account/AccountHeading.vue'
import BaseButton from '@/components/base/BaseButton.vue'
import NavLink from '@/components/common/NavLink.vue'
import FoldAlert from '@/components/motion/FoldAlert.vue'
import { t } from '@/i18n'
import { toTypedSchema } from '@/lib/zodTypedSchema'

defineProps<{
  /** The sentence for a send that failed, or '' while there is none. */
  error: string
  /** The mail is out: the form has given way to the confirmation. */
  sent: boolean
  /** The container is waiting on the server. */
  submitting: boolean
}>()

const emit = defineEmits<{ submit: [email: string] }>()

const { handleSubmit, defineField } = useForm({
  validationSchema: computed(() =>
    toTypedSchema(
      z.object({
        email: z.string().email(),
      })
    )
  ),
})

const [email, emailProps] = defineField('email', vuetifyConfig)

const submit = handleSubmit((value) => {
  emit('submit', value.email)
})
</script>
