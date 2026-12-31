#!/bin/bash
cd "$(dirname "$0")" || exit 1
source venv/bin/activate

# There from the pull until the restart, so that an update that stopped halfway is picked up again by the next run.
PENDING=.update-pending

BEFORE_PULL=$(git rev-parse HEAD)
git pull https://github.com/wolfricoz/banwatch --rebase --force --autostash
AFTER_PULL=$(git rev-parse HEAD)

if [ "$BEFORE_PULL" != "$AFTER_PULL" ]; then
    touch "$PENDING"
fi

if [ ! -f "$PENDING" ]; then
    echo "No updates found. Skipping restart."
    exit 0
fi

echo "Updates detected. Installing dependencies..."
if ! pip install -r requirements.txt; then
    echo "pip install failed. Not restarting."
    exit 1
fi

echo "Checking the settings in main.env..."
if ! python -m scripts.check_env; then
    echo "Settings are missing in main.env. Not restarting. Run update.sh again to fill them in."
    exit 1
fi

if ! alembic upgrade head; then
    echo "Migration failed. Not restarting."
    exit 1
fi

echo "Restarting banwatch..."
if ! sudo supervisorctl restart banwatch; then
    echo "The restart failed."
    exit 1
fi
rm "$PENDING"
