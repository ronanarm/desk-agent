#!/bin/bash

# Required parameters:
# @raycast.schemaVersion 1
# @raycast.title Ask desk
# @raycast.mode silent
# @raycast.packageName Desk Agent
# @raycast.argument1 { "type": "text", "placeholder": "Hand off a task" }

# Hands the request to the running desk and returns immediately; the answer shows up in the dashboard / phone.
desk-agent ask --no-wait "$1" >/dev/null && echo "Sent to desk"
