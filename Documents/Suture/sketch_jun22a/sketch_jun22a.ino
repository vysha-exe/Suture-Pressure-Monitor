int stableValue = 0;        // last confirmed real pressure
const int WARP_LIMIT = 15;  // max change per cycle that counts as real force (not warp)

const int THRESHOLD_LOW = 100;
const int THRESHOLD_HIGH = 200;

const unsigned long SEND_INTERVAL_MS = 80;  // ~12 updates/sec for a responsive graph
unsigned long lastSendMs = 0;

int readFSR() {
  int total = 0;
  for (int i = 0; i < 5; i++) {
    total += analogRead(A0);
    delay(2);
  }
  int fsrRaw = total / 5;
  int val = 375 - fsrRaw;
  if (val < 0) val = 0;
  return val;
}

const char* statusFor(int pressure) {
  if (pressure < THRESHOLD_LOW) return "BELOW 100";
  if (pressure <= THRESHOLD_HIGH) return "BETWEEN 100 AND 200";
  return "ABOVE 200";
}

void setup() {
  Serial.begin(9600);
}

void loop() {
  int current = readFSR();
  int delta = current - stableValue;

  // Only accept the new reading if the change is large enough to be real force
  if (abs(delta) > WARP_LIMIT) {
    stableValue = current;
  }

  unsigned long now = millis();
  if (now - lastSendMs < SEND_INTERVAL_MS) {
    return;
  }
  lastSendMs = now;

  // Live value drives the graph; stable value drives the status indicator
  Serial.print("Pressure: ");
  Serial.print(current);
  Serial.print(" | Stable: ");
  Serial.print(stableValue);
  Serial.print(" | Status: ");
  Serial.println(statusFor(stableValue));
}
