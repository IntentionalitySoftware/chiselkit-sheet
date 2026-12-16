#!/usr/bin/env bash
# Stop every background Sheet engine this kit started (a finished session already stops its own).
pkill -f "chiselkit-bench/kit/bin/workerd serve" && echo "stopped" || echo "none running"
