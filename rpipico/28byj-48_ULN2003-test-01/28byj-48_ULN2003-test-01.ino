#include <Arduino.h>

// Definición de pines para el ULN2003 según tu especificación (GP2 a GP5)
const int PIN_IN1 = 2;
const int PIN_IN2 = 3;
const int PIN_IN3 = 4;
const int PIN_IN4 = 5;

// Secuencia de medios pasos (8 pasos) para el 28BYJ-48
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

int currentStepPattern = 0;
long currentYaw = 0; // Posición actual en grados (0 o 90)

// Prototipos de funciones
void processCommand(String cmd);
void stepMotor(int steps, int delayMs);
void releaseMotors();

void setup() {
  // Configurar pines del motor como salida
  pinMode(PIN_IN1, OUTPUT);
  pinMode(PIN_IN2, OUTPUT);
  pinMode(PIN_IN3, OUTPUT);
  pinMode(PIN_IN4, OUTPUT);
  
  releaseMotors();

  // Iniciar puerto serie a 115200 baudios (como en el diseño)
  Serial.begin(115200);
  while (!Serial) {
    // Esperar a que el puerto serie esté listo
  }
}

void loop() {
  if (Serial.available() > 0) {
    String inputString = Serial.readStringUntil('\n');
    inputString.trim(); // Eliminar espacios o retornos de carro
    if (inputString.length() > 0) {
      processCommand(inputString);
    }
  }
}

void processCommand(String cmd) {
  if (cmd == "PING") {
    Serial.println("OK PONG");
  }
  else if (cmd == "VERSION") {
    Serial.println("OK fw=0.1 proto=1");
  }
  else if (cmd == "STATUS") {
    Serial.println("OK state=IDLE yaw=" + String(currentYaw) + " tilt=0 homed=1 swA=1 swB=0 peak=0.0 locked=0");
  }
  else if (cmd.startsWith("YAW ")) {
    int targetYaw = cmd.substring(4).toInt();
    if (targetYaw == 0 || targetYaw == 90) {
      Serial.println("OK");
      
      // Cálculo de pasos: 1024 medios pasos equivalen a 90 grados según especificación
      int targetSteps = (targetYaw == 90) ? 1024 : 0;
      int stepsToMove = targetSteps - (currentYaw == 90 ? 1024 : 0);
      
      if (stepsToMove != 0) {
        stepMotor(stepsToMove, 0); // 2 ms de retardo por paso como punto de partida
      }
      
      currentYaw = targetYaw;
      Serial.println("! DONE");
    } else {
      Serial.println("ERR BAD_ARG");
    }
  }
  else if (cmd == "RELEASE") {
    releaseMotors();
    Serial.println("OK");
  }
  else if (cmd == "STOP") {
    releaseMotors();
    Serial.println("OK");
  }
  else {
    Serial.println("ERR BAD_CMD");
  }
}

void stepMotor(int steps, int delayMs) {
  int direction = (steps > 0) ? 1 : -1;
  steps = abs(steps);

  for (int i = 0; i < steps; i++) {
    currentStepPattern = (currentStepPattern + direction + stepCount) % stepCount;
    
    digitalWrite(PIN_IN1, halfSteps[currentStepPattern][0]);
    digitalWrite(PIN_IN2, halfSteps[currentStepPattern][1]);
    digitalWrite(PIN_IN3, halfSteps[currentStepPattern][2]);
    digitalWrite(PIN_IN4, halfSteps[currentStepPattern][3]);
    
    delay(delayMs);
  }
  releaseMotors(); // Apagar bobinas al terminar para evitar calentamiento
}

void releaseMotors() {
  digitalWrite(PIN_IN1, LOW);
  digitalWrite(PIN_IN2, LOW);
  digitalWrite(PIN_IN3, LOW);
  digitalWrite(PIN_IN4, LOW);
}