# English Removal & Monolith Migration Checklist

Run these checks **before** deploying Phase 4 (`refactor/phase4-remove-english-backend`):

1. **Run backup script** against the live PostgreSQL container:
   ```bash
   DB_CONTAINER=<postgres_container_name> bash docs/migrations/backup_en_data.sh
   ```
2. **Verify backup integrity** off-host:
   - Confirm `full_pre_cleanup.dump` is non-empty and readable via `pg_restore --list`.
   - Copy the entire `backups/en_removal_*` directory off the VPS (local machine or GCS bucket).
3. **Check paid English wallets / orders** before deleting `lang='en'` rows:
   - Inspect `coin_wallets_en.csv` for `paid_balance > 0`.
   - Inspect `coin_purchase_orders_en.csv` for `status = 'PAID'`.
   - Resolve any manual refund or Linh Thạch conversion before running migrations.
4. **Rehearsal on a cloned database:**
   - Restore `full_pre_cleanup.dump` into a temporary PostgreSQL database.
   - Run `python manage.py migrate` and confirm zero errors.
   - Also run `python manage.py migrate` against a completely empty database to confirm no dangling migration dependencies remain (notably `media` vs `dictionary_en`).
5. **Maintenance window:**
   - Pause traffic or return 503 during Phase 4 migrations.
   - Note that `frontend_nextjs` is refactored in a separate follow-up; `/api/core/dictionary/en/*` and `/api/core/assessments/spellcheck/` will return `404`, and `lang='en'` requests will return `400`.
