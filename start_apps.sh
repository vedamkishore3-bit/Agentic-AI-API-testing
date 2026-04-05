#!/bin/bash

BASE=/home/labuser/Desktop/myproj
VENV=$BASE/venv

echo "Activating virtual environment..."
source $VENV/bin/activate

echo "Setting terminal to UTF-8..."
export LANG=en_US.UTF-8

echo "Starting apps..."

# TelcoDevicesApp
xfce4-terminal --title="TelcoDevicesApp" \
  --command="bash -c 'source $VENV/bin/activate; echo Running TelcoDevicesApp; cd $BASE/TelcoDevicesApp && uvicorn main:app --host 0.0.0.0 --port 8000; exec bash'" &

# TelcoDelarApp
xfce4-terminal --title="TelcoDelarApp" \
  --command="bash -c 'source $VENV/bin/activate; echo Running TelcoDelarApp; cd $BASE/TelcoDelarApp && uvicorn main:app --host 0.0.0.0 --port 8001; exec bash'" &

# Orbyt
xfce4-terminal --title="Orbyt" \
  --command="bash -c 'source $VENV/bin/activate; echo Running Orbyt; cd $BASE/Orbyt && python3 webapp.py; exec bash'" &

echo ""
echo "✅ All apps started!"