#!/bin/bash

BASE=/home/labuser/Desktop/myproj
VENV=$BASE/venv

echo "Activating virtual environment..."
source $VENV/bin/activate

echo "Setting terminal to UTF-8..."
export LANG=en_US.UTF-8

echo "Starting apps..."

# TelcoDevicesApp1
xfce4-terminal --title="TelcoDevicesApp1" \
  --command="bash -c 'echo Running TelcoDevicesApp1; cd $BASE/TelcoDevicesApp1 && uvicorn main:app --host 0.0.0.0 --port 8005; exec bash'" &

# TelcoDelarApp1
xfce4-terminal --title="TelcoDelarApp2" \
  --command="bash -c 'echo Running TelcoDelarApp1; cd $BASE/TelcoDelarApp1 && uvicorn main:app --host 0.0.0.0 --port 8006; exec bash'" &

# Orbyt1
xfce4-terminal --title="Orbyt1" \
  --command="bash -c 'echo Running Orbyt1; cd $BASE/Orbyt1 && python3 webapp.py; exec bash'" &

echo ""
echo "✅ All apps started!"
