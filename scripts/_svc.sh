systemctl status clasrum --no-pager -l | head -30
echo "--- logs"
sudo -n journalctl -u clasrum -n 40 --no-pager
