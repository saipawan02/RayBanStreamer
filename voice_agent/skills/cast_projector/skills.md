# Google Cast projector skill

Use this skill for spoken requests to cast a sample, local document, web page, or browser-compatible live stream to the Dangbei projector through Google Cast.
Use a projector tool only when the current workflow step calls for it.

Named streams are resolved from `stream_resources` exposed by the other registered
skills. For example, “cast the stream from TonyPi” uses the TonyPi skill's configured
camera URL. Pass the registered name "TonyPi camera" as the source. The skill resolves the name.
Aliases such as “Tony Pi” and “Tony Pie” refer to the same source. Resolution selects
the source; it does not assert that its camera service is online or start that service.

“Start projector”, “start the projector”, “start casting”, and “cast something”
start the welcome sample. “Stop projector”, “stop the projector”, and “stop casting”
end the dedicated cast session. These commands control casting, not projector power.
“Cast glasses stream”, “cast camera stream”, and “cast dashboard” open the local
control room at `http://localhost:8090`, which plays the active glasses stream.
The projector mirrors Chrome on this laptop, so localhost is resolved by the laptop.

Use `start_cast_projector` with `source` set to `sample`, an `http(s)` URL, or a local file path. Chrome can open PDFs, HTML, images, and browser-compatible streams from a local file or URL. The phrases “cast live stream” and “cast TonyPi stream” use TonyPi’s configured camera feed at `http://<robot-host>:8081/stream`. Use `stop_cast_projector` for “stop projection” or “stop projector”. Use `cast_projector_status` for projector status questions. The skill casts only the dedicated Chrome tab and does not mirror the desktop. RTSP cannot play directly in Chrome; use an HTTP/HLS/MJPEG page or stream produced by the TonyPi service. The projector and laptop must be on the same network.
