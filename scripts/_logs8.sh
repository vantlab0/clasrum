sudo -n journalctl -u clasrum --since "4 min ago" --no-pager | grep -A 30 "Traceback\|ERROR" | tail -60
