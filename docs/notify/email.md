# Sink: email (SMTP)

```json
{"type": "email", "host": "smtp.example.org", "port": 587, "starttls": true, "ssl": false,
 "user": "alerts@example.org", "password_env": "BOOBOOK_SMTP_PASSWORD",
 "from": "alerts@example.org", "to": ["you@example.org"], "levels": ["⛔"], "title_max_bytes": 64}
```
Standard library `smtplib`. The password is read from the environment variable named in `password_env`,
never from the file. Subjects are cut to `title_max_bytes` UTF-8 bytes (some relays silently drop long
subjects). Outbound SMTP is blocked on many cloud and rented machines; test from the machine that will send.
Only ⛔ by default: a flooded inbox hides the alert that matters.
