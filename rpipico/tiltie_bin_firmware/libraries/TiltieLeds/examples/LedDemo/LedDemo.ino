// TiltieLeds example: plays every animation for 3 seconds, one after another.
// LEDs on GP9..GP14: left column top-to-bottom (red, amber, green), then right column.
#include <TiltieLeds.h>

const uint8_t kPins[6] = {9, 10, 11, 12, 13, 14};
tiltie::LedPanel leds;

const tiltie::LedAnimation kPlaylist[] = {
    tiltie::LedAnimation::Clockwise, tiltie::LedAnimation::CounterClockwise,
    tiltie::LedAnimation::Corner1,   tiltie::LedAnimation::Corner2,
    tiltie::LedAnimation::Corner3,   tiltie::LedAnimation::Corner4,
    tiltie::LedAnimation::Red,       tiltie::LedAnimation::Amber,
    tiltie::LedAnimation::Green,     tiltie::LedAnimation::Flash,
    tiltie::LedAnimation::Play};
const size_t kPlaylistSize = sizeof(kPlaylist) / sizeof(kPlaylist[0]);
size_t nextIndex = 0;

static void playNext() {
  tiltie::LedAnimation a = kPlaylist[nextIndex];
  nextIndex = (nextIndex + 1) % kPlaylistSize;
  Serial.printf("playing %s\n", tiltie::LedPanel::name(a));
  leds.start(a, 3000);                   // stops by itself after 3 s
}

// Called when a timed animation ends: start the next one.
static void onFinished(tiltie::LedAnimation, void*) { playNext(); }

void setup() {
  Serial.begin(115200);
  leds.begin(kPins, 6);                  // default layout: two columns of three
  leds.setFinishedCallback(onFinished);
  playNext();
}

void loop() {
  leds.update();                         // non-blocking
}
