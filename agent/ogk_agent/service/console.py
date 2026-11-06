import logging
import json 
from multiprocessing.connection import Listener 
# đặt mức log  thời gian + mức  độ + nội dung 
logging.basicConfig(
    level=logging.INFO,
    format= "%(asctime)s %(levelname)s %(message)s",
)
# Tạo Pipe để Agent chờ kết nối từ Tray trên cùng máy.
pipe_name = r"\\.\pipe\ogk_agent"
listener = Listener(pipe_name, family="AF_PIPE")
logging.info("Agent console started; Pipe ready to connect")
try:
    while True:
        logging.info("Waiting for Tray on %s", pipe_name)
        connection = listener.accept()  # Dừng tại đây cho đến khi client kết nối.
        logging.info("Tray connected")
        #xử lý client có thể rời đi trước khi gửi request
        try:
            request = json.loads(connection.recv_bytes().decode("utf-8"))
        except EOFError:
            logging.warning("Client disconnected before request")
            connection.close()
            continue # quay lại đàu while để chờ client tiếp theo 
        logging.info("Recieved command: %s", request.get("type"))

       # IPC v1 AGREED: response cho get_status.
        if request.get("type")=="get_status":
            response ={
            "type": "get_status", 
            "ok" : True, 
            "data": {
                "agent_state": "running",
                "policy_version": None,
                "dns_state": "not_started",
                },
            }      
        else:
            logging.warning("Unsupported command")
            response ={
            "type": "error", 
            "ok" : False,
            "error": {"code": "unknown_command"},
            } 
        try:
            connection.send_bytes(json.dumps(response).encode("utf-8"))
        except OSError as exc:
            logging.error("Could not send response: %s", exc)
        connection.close()
except KeyboardInterrupt:
    logging.info("Agent stopped by user") # Chỉ liên quan Ctrl+C tại terminal Agent, không phải lệnh disconnect của client.
finally: 
    listener.close()