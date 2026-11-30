UPDATE connector_instances
SET capabilities_json = '["receive_text","receive_files","send_text"]',
    note = '收发邮件的 catch-all 收件箱'
WHERE id = 'email-routing';
