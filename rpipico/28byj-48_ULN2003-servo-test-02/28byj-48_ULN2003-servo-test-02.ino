#include <Arduino.h>
#include <Servo.h>

// --- PINES Y CONFIGURACIÓN ---
// Stepper 28BYJ-48 con ULN2003 (GP2 a GP5)
const int PIN_IN1 = 2;
const int PIN_IN2 = 3;
const int PIN_IN3 = 4;
const int PIN_IN4 = 5;

// Servomotor SG90 (GP6)
const int PIN_SERVO = 6;
Servo tiltServo;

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

// Variables de estado del mecanismo
volatile int currentStepPattern = 0;
volatile long stepsRemaining = 0;
volatile long totalSteps = 0;
volatile int stepDirection = 1;
long currentYaw = 0;   // 0 o 90 grados
int currentTilt = 0;   // -45 a 45 grados

// Parámetros del temporizador de pasos
const float CRUISE_HZ = 400.0;     // Velocidad de crucero
repeating_timer_t stepTimer;

// Interrupción de hardware para el Stepper
bool stepperTimerCallback(repeating_timer_t *rt) {
  if (stepsRemaining > 0) {
    currentStepPattern = (currentStepPattern + stepDirection + stepCount) % stepCount;
    digitalWrite(PIN_IN1, halfSteps[currentStepPattern][0]);
    digitalWrite(PIN_IN2, halfSteps[currentStepPattern][1]);
    digitalWrite(PIN_IN3, halfSteps[currentStepPattern][2]);
    digitalWrite(PIN_IN4, halfSteps[currentStepPattern][3]);
    
    stepsRemaining--;

    if (stepsRemaining == 0) {
      digitalWrite(PIN_IN1, LOW);
      digitalWrite(PIN_IN2, LOW);
      digitalWrite(PIN_IN3, LOW);
      digitalWrite(PIN_IN4, LOW);
      return false; 
    }

    // Perfil trapezoidal básico de aceleración
    long stepsDone = totalSteps - stepsRemaining;
    float currentHz = CRUISE_HZ;
    long accelSteps = totalSteps / 4; 
    if (stepsDone < accelSteps) {
      currentHz = map(stepsDone, 0, accelSteps, 50, (long)CRUISE_HZ);
    } else if (stepsRemaining < accelSteps) {
      currentHz = map(stepsRemaining, accelSteps, 0, (long)CRUISE_HZ, 50);
    }
    if (currentHz < 10) currentHz = 10;
    
    rt->delay_us = 1000000 / currentHz;
    return true;
  }
  return false;
}

void startMoveYaw(long steps) {
  if (steps == 0) return;
  stepDirection = (steps > 0) ? 1 : -1;
  steps = abs(steps);

  cancel_repeating_timer(&stepTimer);
  totalSteps = steps;
  stepsRemaining = steps;
  add_repeating_timer_us(-20000, stepperTimerCallback, NULL, &stepTimer);
}

void setTiltAngle(int tiltDeg) {
  // Limitar estrictamente el rango de -45 a 45 grados según diseño
  if (tiltDeg < -45) tiltDeg = -45;
  if (tiltDeg > 45) tiltDeg = 45; 
  
  // Mapeamos los 90° de rango (-45 a +45) al ángulo del servo.
  // Si notas que el rango físico sigue siendo corto, puedes ampliar 
  // los grados del servo (por ejemplo, de 30° a 150° en lugar de 45° a 135°).
  int servoAngle = map(tiltDeg, -45, 45, 30, 145);
  
  tiltServo.write(servoAngle);
  currentTilt = tiltDeg;
}


void setup() {
  // Configuración de pines del motor paso a paso
  pinMode(PIN_IN1, OUTPUT);
  pinMode(PIN_IN2, OUTPUT);
  pinMode(PIN_IN3, OUTPUT);
  pinMode(PIN_IN4, OUTPUT);
  
  // Configuración del servomotor
  // Especificamos los microsegundos mínimos y máximos (500 y 2400) 
  // para asegurar que el ES08MA II alcance todo su recorrido de 180°
  tiltServo.attach(PIN_SERVO, 500, 2400);
  setTiltAngle(10); // Posición inicial

  Serial.begin(115200);
  while (!Serial);
}

void loop() {
  if (Serial.available() > 0) {
    String cmd = Serial.readStringUntil('\n');
    cmd.trim();
    
    if (cmd == "PING") {
      Serial.println("OK PONG");
    }
    else if (cmd == "VERSION") {
      Serial.println("OK fw=0.1 proto=1");
    }
    else if (cmd == "STATUS") {
      bool isMoving = (stepsRemaining > 0);
      Serial.println("OK state=" + String(isMoving ? "MOVING" : "IDLE") + 
                     " yaw=" + String(currentYaw) + 
                     " tilt=" + String(currentTilt) + 
                     " homed=1 swA=1 swB=0 peak=0.0 locked=0");
    }
    else if (cmd.startsWith("YAW ")) {
      int targetYaw = cmd.substring(4).toInt();
      if (targetYaw == 0 || targetYaw == 90) {
        Serial.println("OK");
        long targetSteps = (targetYaw == 90) ? 1024 : 0;
        long stepsToMove = targetSteps - (currentYaw == 90 ? 1024 : 0);
        
        if (stepsToMove != 0) {
          startMoveYaw(stepsToMove);
          while (stepsRemaining > 0) { delay(10); }
        }
        currentYaw = targetYaw;
        Serial.println("! DONE");
      } else {
        Serial.println("ERR BAD_ARG");
      }
    }
    else if (cmd.startsWith("TILT ")) {
      int targetTilt = cmd.substring(5).toInt();
      if (targetTilt >= -45 && targetTilt <= 45) {
        Serial.println("OK");
        setTiltAngle(targetTilt);
        delay(300); // Pequeña pausa para que el servo alcance la posición
        Serial.println("! DONE");
      } else {
        Serial.println("ERR SERVO_RANGE");
      }
    }
    else if (cmd == "STOP" || cmd == "RELEASE") {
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