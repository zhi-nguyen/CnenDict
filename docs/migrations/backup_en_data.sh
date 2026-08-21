#!/usr/bin/env bash
set -euo pipefail

# Backup all database data and English-only records before running the
# Phase 4 schema/data migrations that drop dictionary_en and lang='en' rows.
#
# Usage:
#   DB_CONTAINER=<postgres_container> DB_USER=xiaoyue DB_NAME=xiaoyue bash docs/migrations/backup_en_data.sh
#
# Output is written to BACKUP_DIR (default: ./backups/en_removal_<timestamp>).

DB_CONTAINER="${DB_CONTAINER:-db}"
DB_USER="${DB_USER:-xiaoyue}"
DB_NAME="${DB_NAME:-xiaoyue}"
TIMESTAMP="$(date +%Y%m%d_%H%M%S)"
BACKUP_DIR="${BACKUP_DIR:-./backups/en_removal_${TIMESTAMP}}"

mkdir -p "${BACKUP_DIR}"

echo "[1/3] Creating full PostgreSQL custom-format dump..."
docker exec "${DB_CONTAINER}" pg_dump -U "${DB_USER}" -d "${DB_NAME}" -Fc \
  > "${BACKUP_DIR}/full_pre_cleanup.dump"

echo "[2/3] Dumping English-only and legacy mapping tables..."
docker exec "${DB_CONTAINER}" pg_dump -U "${DB_USER}" -d "${DB_NAME}" \
  -t 'dictionary_en_*' \
  -t 'media_zhenmapping' \
  --if-exists \
  --inserts \
  > "${BACKUP_DIR}/en_tables.sql"

echo "[3/3] Exporting lang='en' rows from shared tables to CSV..."
export_csv() {
  local name="$1"
  local query="$2"
  echo "  - ${name}.csv"
  docker exec "${DB_CONTAINER}" psql -U "${DB_USER}" -d "${DB_NAME}" \
    -v ON_ERROR_STOP=1 \
    -c "\copy (${query}) TO STDOUT WITH CSV HEADER" \
    > "${BACKUP_DIR}/${name}.csv"
}

export_csv "assessments_en" "SELECT * FROM assessments_assessmenttask WHERE language = 'en'"
export_csv "exams_en" "SELECT * FROM exams_exam WHERE language = 'en'"
export_csv "notebooks_en" "SELECT * FROM notes_notebook WHERE lang = 'en'"
export_csv "notebook_words_en" "SELECT w.* FROM notes_word w JOIN notes_notebook n ON w.notebook_id = n.id WHERE n.lang = 'en'"
export_csv "flashcard_exercises_en" "SELECT * FROM flashcard_exercises_flashcardexercise WHERE lang = 'en'"
export_csv "flashcard_history_en" "SELECT * FROM flashcard_exercises_userflashcardhistory WHERE lang = 'en'"
export_csv "writing_tasks_en" "SELECT * FROM flashcard_exercises_writingtask WHERE lang = 'en'"
export_csv "chat_personas_en" "SELECT * FROM xiaoyue_chat_chatpersona WHERE learning_language = 'en'"
export_csv "chat_messages_en" "SELECT m.* FROM xiaoyue_chat_chatmessage m JOIN xiaoyue_chat_chatpersona p ON m.persona_id = p.id WHERE p.learning_language = 'en'"
export_csv "chat_summaries_en" "SELECT s.* FROM xiaoyue_chat_chatsummary s JOIN xiaoyue_chat_chatpersona p ON s.persona_id = p.id WHERE p.learning_language = 'en'"
export_csv "coin_wallets_en" "SELECT * FROM gamification_coinwallet WHERE lang = 'en'"
export_csv "coin_transactions_en" "SELECT t.* FROM gamification_cointransaction t JOIN gamification_coinwallet w ON t.wallet_id = w.id WHERE w.lang = 'en'"
export_csv "coin_purchase_orders_en" "SELECT * FROM gamification_coinpurchaseorder WHERE lang = 'en'"
export_csv "study_sessions_en" "SELECT * FROM gamification_studysession WHERE lang = 'en'"
export_csv "user_language_levels_en" "SELECT * FROM gamification_userlanguagelevel WHERE lang = 'en'"
export_csv "exp_transactions_en" "SELECT * FROM gamification_exptransaction WHERE lang = 'en'"
export_csv "reward_rules_en" "SELECT * FROM gamification_rewardrule WHERE lang = 'en'"
export_csv "level_reward_logs_en" "SELECT * FROM gamification_levelrewardlog WHERE lang = 'en'"
export_csv "quests_en" "SELECT * FROM gamification_questdefinition WHERE lang = 'en'"
export_csv "leaderboard_snapshots_en" "SELECT * FROM leaderboard_snapshot WHERE lang = 'en'"
export_csv "word_comments_en" "SELECT * FROM community_wordcomment WHERE lang = 'en'"
export_csv "forum_posts_en" "SELECT * FROM community_forumpost WHERE lang = 'en'"
export_csv "content_reports_en" "SELECT * FROM reports_contentreport WHERE content_type IN ('en_word', 'en_example')"
export_csv "coin_config_all" "SELECT * FROM gamification_coinconfig"
export_csv "volume_limit_config_all" "SELECT * FROM subscriptions_volumelimitconfig"

echo "Done. Backups saved to: ${BACKUP_DIR}"
ls -lh "${BACKUP_DIR}"
