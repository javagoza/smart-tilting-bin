#include <Arduino.h>

// Pines del ULN2003
const int PIN_IN1 = 2;
const int PIN_IN2 = 3;
const int PIN_IN3 = 4;
const int PIN_IN4 = 5;

// Secuencia de medios pasos (8 pasos)
const int stepCount = 8;
const byte halfSteps[8][4] = {
  {1, 0, 0, 0},
  {1, 1, 0, 0},
  {0, 1, 0, 0},
  {0, 1, 1, 0},
  {0, 0, 1, 0},
  {0, 0, 1, 1},
  {0, 0, 0, 1},
  {1, 0, 0, 1}
};

// Variables de control de movimiento
volatile int currentStepPattern = 0;
volatile long stepsRemaining = 0;
volatile long totalSteps = 0;
volatile int stepDirection = 1;
long currentYaw = 0;

// Parámetros de velocidad y aceleración (ajustables según tu firmware.md)
const float CRUISE_HZ = 400.0;     // Velocidad de crucero en Hz (pasos por segundo)
const float ACCEL_RATE = 600.0;    // Aceleración (Hz/s)
repeating_timer_t stepTimer;

// Función de interrupción del temporizador de hardware
bool stepperTimerCallback(repeating_timer_t *rt) {
  if (stepsRemaining > 0) {
    // Avanzar el patrón de bobinas
    currentStepPattern = (currentStepPattern + stepDirection + stepCount) % stepCount;
    digitalWrite(PIN_IN1, halfSteps[currentStepPattern][0]);
    digitalWrite(PIN_IN2, halfSteps[currentStepPattern][1]);
    digitalWrite(PIN_IN3, halfSteps[currentStepPattern][2]);
    digitalWrite(PIN_IN4, halfSteps[currentStepPattern][3]);
    
    stepsRemaining--;

    // Si ya no quedan pasos, apagamos bobinas y detenemos el timer
    if (stepsRemaining == 0) {
      digitalWrite(PIN_IN1, LOW);
      digitalWrite(PIN_IN2, LOW);
      digitalWrite(PIN_IN3, LOW);
      digitalWrite(PIN_IN4, LOW);
      return false; // Detiene la repetición automática del timer
    }

    // Cálculo simplificado de la siguiente pausa (perfil trapezoidal básico)
    long stepsDone = totalSteps - stepsRemaining;
    float currentHz = CRUISE_HZ;
    
    // Rampa de aceleración/deceleración lineal simple
    long accelSteps = totalSteps / 4; // Usar 25% del trayecto para acelerar y 25% para frenar
    if (stepsDone < accelSteps) {
      // Acelerando
      currentHz = map(stepsDone, 0, accelSteps, 50, (long)CRUISE_HZ);
    } else if (stepsRemaining < accelSteps) {
      // Decelerando
      currentHz = map(stepsRemaining, accelSteps, 0, (long)CRUISE_HZ, 50);
    }
    
    if (currentHz < 10) currentHz = 10;
    
    // Convertir Hz a microsegundos para el temporizador
    int64_t nextIntervalUs = 1000000 / currentHz;
    rt->delay_us = nextIntervalUs; // Actualiza el intervalo para la siguiente interrupción
    
    return true; // Continúa el timer con el nuevo intervalo
  }
  return false;
}

void startMove(long steps) {
  if (steps == 0) return;
  
  if (steps > 0) {
    stepDirection = 1;
  } else {
    stepDirection = -1;
    steps = abs(steps);
  }

  // Cancelar temporizador previo si existiera
  cancel_repeating_timer(&stepTimer);

  totalSteps = steps;
  stepsRemaining = steps;

  // Iniciar el temporizador de hardware con una velocidad inicial lenta (ej: 50 Hz = 20000 us)
  add_repeating_timer_us(-20000, stepperTimerCallback, NULL, &stepTimer);
}

void setup() {
  pinMode(PIN_IN1, OUTPUT);
  pinMode(PIN_IN2, OUTPUT);
  pinMode(PIN_IN3, OUTPUT);
  pinMode(PIN_IN4, OUTPUT);
  
  Serial.begin(115200);
  while (!Serial);
}

void loop() {
  if (Serial.available() > 0) {
    String inputString = Serial.readStringUntil('\n');
    inputString.trim();
    
    if (inputString == "PING") {
      Serial.println("OK PONG");
    }
    else if (inputString == "STATUS") {
      bool isMoving = (stepsRemaining > 0);
      Serial.println("OK state=" + String(isMoving ? "MOVING" : "IDLE") + " yaw=" + String(currentYaw) + " tilt=0 homed=1 swA=1 swB=0 peak=0.0 locked=0");
    }
    else if (inputString.startsWith("YAW ")) {
      int targetYaw = inputString.substring(4).toInt();
      if (targetYaw == 0 || targetYaw == 90) {
        Serial.println("OK");
        
        long targetSteps = (targetYaw == 90) ? 1024 : 0;
        long stepsToMove = targetSteps - (currentYaw == 90 ? 1024 : 0);
        
        if (stepsToMove != 0) {
          startMove(stepsToMove);
          // Esperar de forma no bloqueante o dejar que la interrupción trabaje
          while (stepsRemaining > 0) {
            // Aquí la Pico podría seguir atendiendo otras tareas del sistema o watchdog
            delay(10); 
          }
        }
        currentYaw = targetYaw;
        Serial.println("! DONE");
      } else {
        Serial.println("ERR BAD_ARG");
      }
    }
    else if (inputString == "STOP" || inputString == "RELEASE") {
      cancel_repeating_timer(&stepTimer);
      stepsRemaining = 0;
      digitalWrite(PIN_IN1, LOW);
      digitalWrite(PIN_IN2, LOW);
      digitalWrite(PIN_IN3, LOW);
      digitalWrite(PIN_IN4, LOW);
      Serial.println("OK");
    }
  }
}