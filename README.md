# backup-data

Encrypted backup (gpg AES-256), made 2026-12-25-0009. Only the latest backup is kept on this branch.

- `jarvis-mvp-data-2026-12-25-0009.tar.gz.gpg`: `backend/data`.
- `jarvis-mvp-extras-2026-12-25-0009.tar.gz.gpg`: the .env files.

    git clone --single-branch -b backup-data git@github.com:ngocnamk3er/jarvis_eap.git backup && cd backup
    for f in *.gpg; do gpg --batch --pinentry-mode loopback --passphrase-file ~/.config/jarvis-mvp/backup-passphrase -d "$f" | tar -xzf -; done

Then follow docs/HANDOVER.md, "Sao lưu".
