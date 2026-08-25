import websocket
import json
import threading
import time

url = 'ws://127.0.0.1:8001/ws/live/'


def on_message(ws, message):
    print('WS RAW MESSAGE:', message)
    try:
        data = json.loads(message)
        print('WS PARSED JSON:', json.dumps(data, indent=2))
        # If message uses 'payload' envelope, show inner payload
        if isinstance(data, dict) and 'payload' in data:
            print('WS PAYLOAD:', json.dumps(data['payload'], indent=2))
            if isinstance(data['payload'], dict) and 'reading' in data['payload']:
                print('Reading summary:', data['payload']['reading'])
    except Exception as e:
        print('WS JSON parse error:', e)

def on_error(ws, error):
    print('WS ERR:', error)

def on_close(ws, close_status_code, close_msg):
    print('WS CLOSED')

def on_open(ws):
    print('WS OPEN')
    # send a hello if server expects any handshake
    try:
        ws.send(json.dumps({'type': 'hello', 'time': time.time()}))
    except Exception:
        pass

if __name__ == '__main__':
    websocket.enableTrace(False)
    ws = websocket.WebSocketApp(url,
                              on_open=on_open,
                              on_message=on_message,
                              on_error=on_error,
                              on_close=on_close)
    # reconnect loop
    while True:
        try:
            ws.run_forever()
        except Exception as e:
            print('WS run_forever error:', e)
        print('WS connection dropped, reconnecting in 2s...')
        time.sleep(2)
