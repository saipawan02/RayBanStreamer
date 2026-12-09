# TonyPi skill

Use this skill for spoken requests to connect, control, stop, disconnect, or check TonyPi.
Use a TonyPi tool only when the current workflow step calls for it.

Use `tonypi_find_target` to locate a target in TonyPi's own camera and report its
measured width in pixels. Use `tonypi_approach_target` to walk up to or stand near a
target. Pass either its exact configured name as `target` or pass `color` and `shape`.
For example, a red ball has color `red` and shape `round`, and a blue box or card can
have color `blue` and shape `rectangular`. These shape values describe the visible
silhouette. Ask which target the user means if it cannot be matched reliably.
The approach stops facing the target at a calibrated gap. Ask for clarification if
positioning at a specified side is essential. If the tool cannot approach the target,
report the tool's result and stop. Only report arrival when the tool confirms it.

When the upper-body tools are available, use `tonypi_get_actuator_status` to read the head,
arm and gripper status. Use `tonypi_look` for head-only directions and `tonypi_set_gripper`
for a named hand. These are separate from turning or walking the body. Head and gripper
commands require an existing TonyPi connection. An accepted command does not confirm
that the mechanism reached its requested position.

Use `robot_action` for `forward`, `backward`, `turn_left`, `turn_right`, `stand`, and `wave`. When no robot is connected, the agent identifies TonyPi from a recent camera frame before dispatching the action; the skill connects automatically. Later actions reuse the connection. Questions about the identified robot also establish the connection. Use `connect_tonypi` for an explicit connection request, `robot_status` for connection questions, and `disconnect_tonypi` to stop and forget TonyPi. Map “stop” to `stand`. Never invent an action.

The connect tool opens SSH as `pi` to the selected TonyPi host. If its control service is down, it runs `cd ~/wtlite && ./strt.sh` through that SSH session and waits for port 8082. The disconnect tool sends `stand` and closes the SSH connection. A new glasses session clears the selected robot and closes its connection.

Movement actions run for 0.8 seconds before the tool sends `stand`. The tool checks the allowed actions and robot connection before sending HTTP requests.
