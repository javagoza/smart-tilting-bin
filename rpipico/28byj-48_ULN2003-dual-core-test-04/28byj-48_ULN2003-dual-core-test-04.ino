#include <Arduino.h>
#include <Servo.h>

// --- PINES Y CONFIGURACIÓN ---
const int PIN_IN1 = 2;
const int PIN_IN2 = 3;
const int PIN_IN3 = 4;
const int PIN_IN4 = 5;

const int PIN_SERVO = 6;
Servo tiltServo;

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

// --- VARIABLES COMPARTIDAS ---
volatile long targetStepsToMove = 0; 
volatile bool isStepperMoving = false; 
volatile bool emergencyStopFlag = false; 
int currentYaw = 0;          
int currentTilt = 0;                  

// ==========================================================================
// CORE 1: TIEMPO REAL (Control del motor con comprobación de parada)
// ==========================================================================
void setup1() {
  pinMode(PIN_IN1, OUTPUT);
  pinMode(PIN_IN2, OUTPUT);
  pinMode(PIN_IN3, OUTPUT);
  pinMode(PIN_IN4, OUTPUT);
}

void loop1() {
  if (targetStepsToMove != 0) {
    isStepperMoving = true;
    long steps = targetStepsToMove;
    targetStepsToMove = 0; 

    int direction = (steps > 0) ? 1 : -1;
    steps = abs(steps);
    int currentStepPattern = 0;
    
    for (long i = 0; i < steps; i++) {
      if (emergencyStopFlag) {
        break; 
      }

      currentStepPattern = (currentStepPattern + direction + stepCount) % stepCount;
      
      digitalWrite(PIN_IN1, halfSteps[currentStepPattern][0]);
      digitalWrite(PIN_IN2, halfSteps[currentStepPattern][1]);
      digitalWrite(PIN_IN3, halfSteps[currentStepPattern][2]);
      digitalWrite(PIN_IN4, halfSteps[currentStepPattern][3]);
      
      int delayUs = 2500; 
      if (i < 100) {
        delayUs = map(i, 0, 100, 8000, 2500); 
      } else if (steps - i < 100) {
        delayUs = map(steps - i, 0, 100, 2500, 8000); 
      }
      
      delayMicroseconds(delayUs);
    }

    digitalWrite(PIN_IN1, LOW);
    digitalWrite(PIN_IN2, LOW);
    digitalWrite(PIN_IN3, LOW);
    digitalWrite(PIN_IN4, LOW);
    
    isStepperMoving = false;
    emergencyStopFlag = false;
  }
  
  delay(1);
}

// ==========================================================================
// CORE 0: PROTOCOLO Y SERVO
// ==========================================================================
void setup() {
  tiltServo.attach(PIN_SERVO, 500, 2400);
  setTiltAngle(0);

  Serial.begin(115200);
  while (!Serial);
}

void setTiltAngle(int tiltDeg) {
  if (tiltDeg < -45) tiltDeg = -45;
  if (tiltDeg > 45) tiltDeg = 45;
  
  int servoAngle = map(tiltDeg, -45, 45, 45, 135);
  tiltServo.write(servoAngle);
  currentTilt = tiltDeg;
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
      Serial.println("OK state=" + String(isStepperMoving ? "MOVING" : "IDLE") + 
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
          targetStepsToMove = stepsToMove; 
          
          // Esperar mientras se mueve, permitiendo abortar al vuelo con STOP
          while (isStepperMoving) {
            if (Serial.available() > 0) {
              String urgentCmd = Serial.readStringUntil('\n');
              urgentCmd.trim();
              if (urgentCmd == "STOP" || urgentCmd == "RELEASE") {
                emergencyStopFlag = true;
                targetStepsToMove = 0;
              }
            }
            delay(5);
          }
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
        delay(300); 
        Serial.println("! DONE");
      } else {
        Serial.println("ERR SERVO_RANGE");
      }
    }
    else if (cmd == "STOP" || cmd == "RELEASE") {
      emergencyStopFlag = true;
      targetStepsToMove = 0;
      
      digitalWrite(PIN_IN1, LOW);
      digitalWrite(PIN_IN2, LOW);
      digitalWrite(PIN_IN3, LOW);
      digitalWrite(PIN_IN4, LOW);
      
      Serial.println("OK");
    }
  }
}