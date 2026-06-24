int stableValue = 0;
const int WARP_LIMIT = 15;

const int THRESHOLD_LOW = 100;
const int THRESHOLD_HIGH = 200;

const unsigned long SEND_INTERVAL_MS = 80;
unsigned long lastSendMs = 0;

const int PRESSURE_MAX = 375;

int readFSR() {
  long total = 0;
  for (int i = 0; i < 5; i++) {
    total += analogRead(A0);
    delay(2);
  }
  int fsrRaw = total / 5;
  int val = PRESSURE_MAX - fsrRaw;
  if (val < 0) val = 0;
  if (val > PRESSURE_MAX) val = PRESSURE_MAX;
  return val;
}

const char* statusFor(int pressure) {
  if (pressure < THRESHOLD_LOW) return "BELOW 100";
  if (pressure <= THRESHOLD_HIGH) return "BETWEEN 100 AND 200";
  return "ABOVE 200";
}

void setup() {
  Serial.begin(9600);
  pinMode(A0, INPUT);
}

void loop() {
  int current = readFSR();

  if (abs(current - stableValue) > WARP_LIMIT) {
    stableValue = current;
  }

  unsigned long now = millis();
  if (now - lastSendMs < SEND_INTERVAL_MS) {
    return;
  }
  lastSendMs = now;

  Serial.print("Pressure: ");
  Serial.print(current);
  Serial.print(" | Stable: ");
  Serial.print(stableValue);
  Serial.print(" | Status: ");
  Serial.println(statusFor(stableValue));
}
