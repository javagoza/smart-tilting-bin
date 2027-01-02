# Tiltie Drop Viewer: user manual

A web page to browse the drops stored by
[smart-tilting-bin](https://github.com/javagoza/smart-tilting-bin) on a Raspberry Pi CM4.
It needs only Python 3 (standard library). No internet connection is required.

## Install
Copy this folder to the CM4, open a terminal inside it and run:

    sudo mkdir -p /opt/tiltie-drop-viewer
    sudo cp viewer.py evaluation.py benchmark.py index.html eval.html /opt/tiltie-drop-viewer/
    sudo cp tiltie-drop-viewer.service /etc/systemd/system/
    sudo systemctl daemon-reload
    sudo systemctl enable --now tiltie-drop-viewer

Open `http://<cm4-address>:8080` from a computer or phone on the same network.
Run `hostname -I` on the CM4 to find its address.

## Try it without the service
    python3 viewer.py --data /path/to/data/drops

## Use
- The list shows the newest drops first and refreshes every 5 seconds.
- Search by item name or filter by compartment. A label chosen by the user takes priority.
- Select a drop to see its photo, sound, verdict, LCD text, signals and raw data.
- The confidence gauge shows the confidence of the stored answer.
- The MFCC charts show C0 to C12: bars are the mean, lines the standard deviation.
  Point at a bar to read its values. C0 may be clipped so the other bars stay readable.

Signal values are computed by this viewer from the stored files, so they can differ
from those of the classification service.

## Evaluation (`/eval`)
1. In `tiltie.toml` enable `[audio]`, and enable `[actuation]` with calibrated steps.
2. Drop at least 10 items per category, then set the true category and mechanical result on `/eval`.
3. Classify each labelled drop with and without the extra signals (this makes paid API calls):

       cd /opt/tiltie-drop-viewer
       sudo python3 benchmark.py --eval-dir /var/lib/tiltie-drop-viewer

4. Reload `/eval`. Cost needs a classification service that returns `usage` token counts.
   Check current prices and set them with `--price-in` and `--price-out`.

Cycle time runs from the start of analysis until the bin begins to get ready again. It includes the
decision window and manual selection, but not the impact capture before analysis.

## Troubleshooting
| Problem | Solution |
|---|---|
| "No drops yet" | Check that `--data` matches `data.dir` in `tiltie.toml`. |
| Empty list although files exist | The service user needs read access to the folder. |
| Page does not open | Run `journalctl -u tiltie-drop-viewer -e`. |
| No photo | Check that `data.save_images = true`. |
| No audio | Enable `[audio]` in `tiltie.toml`. |

## Security
There is no password or encryption. Use it only on a trusted network and do not
expose the port to the internet.
