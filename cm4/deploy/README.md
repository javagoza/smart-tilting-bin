# Deploy Tiltie to a Raspberry Pi CM4

## Prepare the CM4

1. Enable SSH, I2C and the serial interface with `raspi-config`, and add the `config.txt` lines of the
   [installation guide](../README.md#install-on-the-cm4) (the gesture sensor uses a second bus, I2C3).
2. Confirm hardware paths:

```bash
ls -l /dev/i2c-1 /dev/i2c-3 /dev/ttyAMA0 /dev/video0
```

3. Record the CM4 IP address and SSH username.

## Deploy from Windows

Run PowerShell from the project directory:

```powershell
.\deploy\deploy.ps1 -HostName 192.168.1.50 -User pi
```

The script uploads the source, creates `/opt/tiltie/.venv`, installs the package and registers `tiltie.service`.

Before moving the mechanism, keep `[actuation] enabled = false` in `config/tiltie.toml`.

## Manage on the CM4

```bash
sudo systemctl start tiltie
sudo systemctl status tiltie
sudo journalctl -u tiltie -f
sudo systemctl restart tiltie
sudo systemctl stop tiltie
```

Run hardware checks interactively before enabling the service:

```bash
cd /opt/tiltie
.venv/bin/python -m tiltie selftest --config config/tiltie.toml
```

OpenSSH key authentication is recommended. SSH password authentication is also supported by the first `ssh` prompt.
