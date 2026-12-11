import cv2
from glob import glob
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from socketserver import ThreadingMixIn
from threading import Lock

PORT = 8081  # Custom port running parallel to default 8080
FRAME_WIDTH = 640
FRAME_HEIGHT = 480
FPS = 30

# The by-id symlink follows the USB camera when Linux assigns a new video number.
camera_path = next(iter(sorted(glob('/dev/v4l/by-id/*-video-index0'))), '/dev/video0')
cap = cv2.VideoCapture(camera_path, cv2.CAP_V4L2)
if not cap.isOpened():
    raise RuntimeError(f'Could not open TonyPi camera at {camera_path}')
capture_lock = Lock()
cap.set(cv2.CAP_PROP_FRAME_WIDTH, FRAME_WIDTH)
cap.set(cv2.CAP_PROP_FRAME_HEIGHT, FRAME_HEIGHT)
cap.set(cv2.CAP_PROP_FPS, FPS)

class ThreadedHTTPServer(ThreadingMixIn, HTTPServer):
    """Allows multiple clients/browser tabs to view the stream without blocking."""
    daemon_threads = True

class MJPEGHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path in ['/', '/stream']:
            self.send_response(200)
            self.send_header('Content-Type', 'multipart/x-mixed-replace; boundary=mjpgframe')
            self.send_header('Cache-Control', 'no-store, no-cache, must-revalidate, pre-check=0, post-check=0, max-age=0')
            self.send_header('Pragma', 'no-cache')
            self.end_headers()

            try:
                while True:
                    with capture_lock:
                        ret, frame = cap.read()
                    if not ret:
                        time.sleep(0.01)
                        continue

                    # Encode frame to JPEG
                    _, jpeg = cv2.imencode('.jpg', frame, [int(cv2.IMWRITE_JPEG_QUALITY), 70])
                    frame_bytes = jpeg.tobytes()

                    # Send boundary header and JPEG bytes
                    self.wfile.write(b'--mjpgframe\r\n')
                    self.send_header('Content-Type', 'image/jpeg')
                    self.send_header('Content-Length', str(len(frame_bytes)))
                    self.end_headers()
                    self.wfile.write(frame_bytes)
                    self.wfile.write(b'\r\n')

                    time.sleep(1 / FPS)
            except (ConnectionResetError, BrokenPipeError):
                pass  # Client closed browser tab
        else:
            self.send_error(404)

if __name__ == '__main__':
    server = ThreadedHTTPServer(('0.0.0.0', PORT), MJPEGHandler)
    print(f"--- Parallel MJPEG Stream active on http://192.168.149.1:{PORT}/stream ---")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        cap.release()
        server.server_close()
        print("\nStream stopped.")
