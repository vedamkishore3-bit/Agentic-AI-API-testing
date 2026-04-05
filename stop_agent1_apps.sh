#!/bin/bash

set -e

echo "Stopping apps and freeing ports..."

BASE="/home/labuser/Desktop/myproj"

declare -A APP_PORTS=(
    ["TelcoDevicesApp1"]=8005
    ["TelcoDelarApp1"]=8006
    ["Orbyt1"]=7861
)

for APP in "${!APP_PORTS[@]}"
do
    PORT=${APP_PORTS[$APP]}
    echo "----------------------------------------"
    echo "Checking $APP on port $PORT..."

    PIDS=$(lsof -t -i:$PORT)

    if [ -z "$PIDS" ]; then
        echo "✅ $APP (port $PORT) is already stopped"
    else
        for PID in $PIDS; do

            CMD=$(ps -p $PID -o cmd=)

            echo "⚠️ Found process on port $PORT"
            echo "PID: $PID"
            echo "Command: $CMD"

            # ✅ Improved safety check (handles Orbyt also)
            if [[ "$CMD" != *"$BASE"* && "$CMD" != *"webapp.py"* && "$CMD" != *"uvicorn"* ]]; then
                echo "⛔ Skipping PID $PID (not a target app)"
                continue
            fi

            echo "Attempting graceful shutdown..."
            kill $PID

            sleep 2

            # Force kill if still alive
            if ps -p $PID > /dev/null 2>&1; then
                echo "Force killing PID $PID..."
                kill -9 $PID
            fi

            echo "✅ Process stopped (PID: $PID)"
        done
    fi

    echo ""
done

echo "🎉 All apps stopped!"
