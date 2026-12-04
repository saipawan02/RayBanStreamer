# TonyPi skill

Use this skill for spoken requests to connect, control, stop, disconnect, or check TonyPi.
Choose exactly one declared tool per request. If the request is unrelated or unclear, call no tool.

Use `robot_action` for `forward`, `backward`, `turn_left`, `turn_right`, `stand`, and `wave`. When no robot is connected, the agent identifies TonyPi from a recent camera frame before dispatching the action; the skill connects automatically. Later actions reuse the connection. Questions about the identified robot also establish the connection. Use `connect_tonypi` for an explicit connection request, `robot_status` for connection questions, and `disconnect_tonypi` to stop and forget TonyPi. Map “stop” to `stand`. Never invent an action.

The connect tool opens SSH as `pi` to the selected TonyPi host. If its control service is down, it runs `cd ~/wtlite && ./strt.sh` through that SSH session and waits for port 8082. The disconnect tool sends `stand` and closes the SSH connection. A new glasses session clears the selected robot and closes its connection.

Movement actions run for 0.8 seconds before the tool sends `stand`. The tool checks the allowed actions and robot connection before sending HTTP requests.
