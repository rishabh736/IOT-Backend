# Yantra Kavach Backend — JWT-free

This backend removes the JWT login system. The ESP32 device is automatically
registered in the database when the backend starts. No manual device-provisioning
API request is required.

## Default automatic device registration

- Device ID: `YK-ESP32-001`
- Machine ID: `01`
- Label: `Yantra Kavach ESP32 Sensor`
- Header required by ESP32: `X-Device-Key`
- Demo key: `8264917352046819`

The included numeric key is a demo value. Before public/real deployment, replace it
with a private 12–16 digit value in the backend environment and ESP32 firmware.
The backend stores only the SHA-256 hash in the devices table; it does not store
the readable key. Do not publish the key in GitHub.

## Run locally (Windows)

1. Extract the ZIP.
2. Open this folder in VS Code.
3. Double-click `run_backend.bat`, or run:

   ```powershell
   python -m venv .venv
   .venv\Scripts\activate
   pip install -r requirements.txt
   python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
   ```

4. Open `http://127.0.0.1:8000/docs`.

## Render deployment

- Root Directory: `.` (the folder containing this README and requirements.txt)
- Build Command: `pip install -r requirements.txt`
- Start Command: `python -u -m uvicorn app.main:app --host 0.0.0.0 --port $PORT`

Set these Render environment variables:
- `DEVICE_ID=YK-ESP32-001`
- `MACHINE_ID=01`
- `DEVICE_API_KEY=<your-private-12-to-16-digit-key>`
- `CORS_ORIGINS=<your-frontend-origin>`

For persistent production data, use a managed PostgreSQL database and set
`DATABASE_URL` to its connection string. SQLite on an ephemeral hosting
filesystem may lose data after restart/redeploy.

## ESP32 request

POST `/api/ingest/readings`

Headers:
- `Content-Type: application/json`
- `X-Device-Key: <same value as DEVICE_API_KEY>`

Example JSON body:

```json
{
  "machine_id": "01",
  "temperature_raw": 1850,
  "sound_analog": 1250,
  "sound_digital": 1,
  "vibration": 9.81,
  "voltage": 230.5,
  "current": 2.15,
  "power": 450.0,
  "energy": 1.25,
  "frequency": 50.0
}
```

The backend preserves all fields in `machines.readings_json`. It does not
pretend `temperature_raw` is Celsius. To update dashboard temperature, send a
calibrated `temperature_c` value. Likewise, confirm/calibrate vibration units
before treating the reading as mm/s.

## Useful endpoints

- `GET /` — service status
- `GET /health` — health check
- `GET /api/config` — configured device/machine IDs (no secret)
- `GET /api/devices` — auto-registered devices
- `GET /api/machines` — machines and latest readings
- `GET /api/sensors` — sensor rows
- `GET /api/alerts` — alerts
- `GET /api/maintenance` — maintenance tasks
- `GET /api/settings/thresholds` — thresholds
- `GET /api/predictions` — simple threshold-based risk output
- `GET /api/analytics` — dashboard summary
- `GET /api/ingest/log` — accepted/rejected ingestion log
- `POST /api/ingest/readings` — ESP32 telemetry ingestion

## Security note

JWT login and role checks are removed. Dashboard and management endpoints are
therefore open to anyone who can reach the backend. Only ESP32 ingestion is
protected by the device key. Do not expose this configuration publicly for a
production system without adding suitable access control at the network/API
gateway level.


## ESP32 firmware constants

Use these values in your Arduino sketch (replace the demo key with your own private
numeric key before public deployment):

```cpp
const char* DEVICE_ID = "YK-ESP32-001";
const char* DEVICE_KEY = "8264917352046819";
```

Send the key in the `X-Device-Key` request header. The backend automatically creates
the device record on startup if it does not exist. On later restarts it reuses the
same record and refreshes its configured machine/key hash; no manual registration
request is needed.
