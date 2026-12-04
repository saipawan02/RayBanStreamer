# TonyPi connection

The spoken **connect TonyPi** request calls `connect_tonypi` in `tools.py`. It opens an SSH connection as `pi` to the configured robot host, then runs this command if the control service is not already listening on port 8082:

```sh
cd ~/wtlite && ./strt.sh
```

The tool reports success only after port 8082 responds. It keeps the SSH connection for the selected robot. **Disconnect TonyPi** sends `stand` and closes that SSH connection. The service started by `strt.sh` may remain running after disconnect.

The robot's SSH host key must already be trusted in `~/.ssh/known_hosts`. Use an SSH key or set `TONYPI_SSH_PASSWORD` in the ignored `voice_agent/.env` file. Never commit credentials.
