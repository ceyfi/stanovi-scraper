#!/usr/bin/env bash
# Satni run u Claude Code cloud sesiji (zakazani zadatak).
# Povuče granu, pokrene scraper bez Halo sajtova, sačuva seen_cloud.json na granu.
set -u
cd "$(dirname "$0")"
BRANCH=claude/twitter-access-messaging-anytjb
git fetch -q origin "$BRANCH" && git merge -q --no-edit FETCH_HEAD
pip install -q -r requirements.txt 2>/dev/null
if [ -z "${TELEGRAM_TOKEN:-}" ] || [ -z "${TELEGRAM_CHAT_ID:-}" ]; then
  echo "UPOZORENJE: TELEGRAM_TOKEN ili TELEGRAM_CHAT_ID nisu podeseni u okruzenju"
fi
python scraper.py --cloud 2>&1 | grep -vE "InsecureRequestWarning|warnings.warn" | tail -12
git add seen_cloud.json web/listings.json web/stats.json runs_cloud.json $( [ -f kriterijumi.json ] && echo kriterijumi.json )
if ! git diff --staged --quiet; then
  git commit -q -m "chore: update seen_cloud.json i web oglasi"
  for i in 1 2 3 4; do git push -q origin "HEAD:$BRANCH" && break; sleep $((i*2)); git fetch -q origin "$BRANCH" && git merge -q --no-edit FETCH_HEAD; done
fi
