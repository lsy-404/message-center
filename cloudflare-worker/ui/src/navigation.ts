export type MessageView = 'chat' | 'mail' | 'sms'

export interface MessageTarget {
  view: MessageView
  connectorId?: string
  conversation?: string
  mailMessage?: string
  messageId?: string
  q?: string
  inferConversation?: boolean
}
