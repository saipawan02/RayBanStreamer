# TonyPi balance service

Use tonypi_call_tool for every operation in this guide. It automatically checks readiness
and returns follow-up status for motion. Never add separate status calls around an action.
A greeting gesture uses {"tool_name":"do_action","arguments":{"name":"wave","wait":true}}.
Identification, balance_status and list_actions do not perform gestures. A photo
cannot establish that an action was executed. Never report motion from a dry run.

Use balance_status only for an explicit status or connection request. The wrapper checks
that state is running and phase is balance before movement. If waiting, ask the user to check that the
robot is upright and powered. If busy, wait. Never queue a sequence. Wait for each
result before selecting another movement. After a fall allow about ten seconds
for recovery and recheck status. After repeated falls recommend a 20-minute rest.

Use balanced_move for walking and turning. Forward and backward steps round up to
pairs. Backward walking is experimental. Use stop_balanced_move to finish the
current cycle and clear queued moves. Balancing stays on.

Use list_actions for gesture discovery when needed. Use slow of at least
1.5 for kicks. TonyPi cannot pick up objects from the floor. Only use move_up
for an object between the hands on a waist-high support.

Use camera_snapshot for TonyPi's view and look_around for a head sweep.
Describe only returned images. Use the glasses camera for the wearer's view.
Use move_head for pan and tilt, or center_head to face forward.
The balance service alone owns the servos. Never start other servo controllers.
