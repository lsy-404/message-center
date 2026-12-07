const MAIL_ERRORS: Record<string, string> = {
  mail_provider_unavailable: '邮箱服务暂时不可用，或服务器没有配置这个邮箱的接入',
  mail_reauthorize_required: '邮箱授权已失效，请在接入管理中重新授权',
  mail_account_disconnected: '邮箱已断开',
  mail_account_not_found: '找不到这个邮箱',
  mail_account_already_linked: '这个邮箱已被其他管理员连接',
  mail_oauth_denied: '已取消授权',
  mail_oauth_failed: '授权没有完成，请重试',
  mail_oauth_state_invalid: '授权已过期，请重新连接',
  mail_offline_access_required: '授权缺少离线访问权限，请重新连接',
  mail_permissions_missing: '授权缺少收发邮件的权限，请重新连接并勾选全部权限',
  mail_identity_unavailable: '无法读取邮箱地址',
  mail_from_not_allowed: '不能用这个地址发信',
  mail_recipient_not_allowed: '经 Email Routing 收到的邮件只能回复原发件人',
  mail_reply_target_not_found: '找不到要回复的原邮件',
  mail_reply_target_required: '请先选择要回复的邮件',
  mail_single_recipient: '一封邮件只能发给一个收件人',
  invalid_mail_draft: '收件人、主题或正文不完整',
  message_too_large: '正文超过 20000 字',
  empty_message: '正文为空',
  mail_delivery_uncertain: '邮件已提交但未确认送达，请在已发送中复核后再决定是否重发',
  mail_send_failed: '发送失败',
  email_sending_not_configured: '服务器没有配置 Email Routing 发信',
  mail_translate_unavailable: '服务器没有配置翻译（Workers AI）',
  mail_translate_failed: '翻译失败，请稍后重试',
  mail_translate_too_large: '邮件太长，暂不支持翻译',
  mail_unsupported: '这里不支持此操作',
  mail_draft_missing: '草稿已不存在',
  email_not_found: '邮件不存在',
  invalid_mail_state: '邮件操作无效',
  invalid_message_id: '邮件不存在',
  filtered_message_not_found: '这封邮件已不在已过滤中',
  idempotency_key_conflict: '同一封邮件正在发送，请稍候再试',
}

export function mailErrorText(error: unknown) {
  const code = error instanceof Error ? error.message : typeof error === 'string' ? error : ''
  return MAIL_ERRORS[code] || code || '操作失败'
}
