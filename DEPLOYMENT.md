# Production deployment checklist

Use this checklist for a private institution deployment. The application fails closed during
production startup when a blocking preflight check is not ready.

## Required configuration

1. Copy `.env.example` to a private `.env` file and set `LIBRARY_ENV=production`.
2. Generate a unique `LIBRARY_SECRET_KEY` with
   `python -c "import secrets; print(secrets.token_hex(32))"`.
3. Generate a Fernet key for `LIBRARY_BACKUP_KEY` with
   `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`.
4. Set `LIBRARY_TRUSTED_HOSTS` to the exact host names accepted by the public proxy,
   separated by commas. Do not use `*`.
5. Set `LIBRARY_WEBAUTHN_RP_ID` to the public host and
   `LIBRARY_WEBAUTHN_ORIGIN` to its `https://` origin.
6. Keep secrets out of source control and provide them through the deployment secret store
   or an access-restricted environment file.

## Release and startup

1. Put a TLS-terminating reverse proxy in front of the loopback-bound web port. Redirect HTTP
   to HTTPS and forward the original host and scheme headers.
2. Run the non-mutating release check before accepting traffic:

   ```sh
   python -m backend.library_app.workers.preflight --json
   ```

3. Start the Compose services with `docker compose up --build -d`. The web service runs the
   same checks after migrations and refuses to start if production checks fail.
4. Verify `/livez`, `/readyz`, `/healthz`, `/queuez`, and `/preflight` through the private
   network. `/readyz` is the container health check; `/preflight` should report `ready`.
5. Create or verify the first administrator only through the private deployment path.

## Backups and recovery

- Keep encrypted backups on protected storage outside the application host. The backup worker
  writes to `/backup` and mirrors to `/offsite`.
- Test a restore into a separate database before every release that changes the schema.
- Do not restore over the live database. Restore to a new file, validate login, inventory,
  members, and open loans, then switch `LIBRARY_DATABASE_FILE` during a planned maintenance
  window.
- Keep the previous image and the previous database backup available for rollback.

## Security review before launch

- Confirm the browser shows a valid certificate and HTTPS redirect.
- Confirm the deployment hostname is in `LIBRARY_TRUSTED_HOSTS` and no wildcard is used.
- Confirm session cookies are `Secure`, `HttpOnly`, and `SameSite=Lax`.
- Confirm staff MFA/passkeys are available and that administrator accounts use unique passwords.
- Confirm backup key, database credentials, and OIDC/SMTP/payment secrets are stored privately.
- Review the system-health page and application logs after the first request.
