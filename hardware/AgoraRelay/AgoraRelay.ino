// AGORA supervised Uno R3. Active-LOW relay board ONLY, COM to NO.
// D2..D5 external 10k pull-ups. D8 float closed to GND when water is available.
// A0..A3 external 100k pull-downs. Read RELAY.md before applying motor power.
#include <avr/wdt.h>
#include <SPI.h>
#include <MFRC522.h>
MFRC522 reader(10, 9);
const byte pump[] = {2,3,4,5};
const byte floatPin = 8;
unsigned long started[4], lastFrame, lastKeep;
unsigned int frame, pulseMs, token;
byte running;
bool dosed[4], used, permitted, manual;
int raw[4];

bool wet() { return digitalRead(floatPin)==LOW; }
bool valid(int n) { return n > 0 && n < 1023; }

void setup() {
  wdt_disable();
  for (byte pin : pump) {
    digitalWrite(pin,HIGH);
    pinMode(pin,OUTPUT);
  }
  pinMode(floatPin,INPUT_PULLUP);
  Serial.begin(115200);
  SPI.begin();
  reader.PCD_Init();
  wdt_enable(WDTO_1S);
}

void finish(bool complete) {
  for (byte pin : pump) digitalWrite(pin,HIGH);
  permitted = false;
  if (!running) return;
  byte channel = running;
  running = 0;
  manual = false;
  Serial.print(F("END ")); Serial.print(token);
  Serial.print(' '); Serial.print(channel);
  Serial.println(complete ? F(" OK") : F(" STOP"));
}

unsigned long cooldown(byte i) {
  unsigned long elapsed = millis()-started[i];
  return dosed[i] && elapsed < 300000UL ? 300000UL-elapsed : 0;
}

void report() {
  if (++frame == 0) frame++;
  used = false;
  for (byte i=0;i<4;i++) {
    analogRead(A0+i);
    long sum = 0;
    for (byte j=0;j<8;j++) sum += analogRead(A0+i);
    raw[i] = sum/8;
  }
  permitted = wet() && !running;
  Serial.print(F("TEST1 ")); Serial.println((cooldown(0)+999)/1000);
  Serial.print(F("RELAY ")); Serial.print(frame);
  for (int n : raw) { Serial.print(' '); Serial.print(n); }
  Serial.print(' '); Serial.print(wet() ? 1 : 0);
  Serial.print(' '); Serial.println(running);
}

// Read only the factory UID. No tag memory access is needed.
void scanUid() {
  if (running) { Serial.println(F("TAG BUSY")); return; }
  permitted = false;
  byte version = reader.PCD_ReadRegister(MFRC522::VersionReg);
  if (!version || version == 255) {
    reader.PCD_Init();
    version = reader.PCD_ReadRegister(MFRC522::VersionReg);
    if (!version || version == 255) { Serial.println(F("TAG READER")); return; }
  }
  byte atqa[2], size = sizeof(atqa);
  if (reader.PICC_WakeupA(atqa,&size) != MFRC522::STATUS_OK || !reader.PICC_ReadCardSerial()) {
    reader.PCD_AntennaOff();
    delay(25);
    reader.PCD_AntennaOn();
    delay(15);
    Serial.println(F("TAG MISSING")); return;
  }
  Serial.print(F("TAG UID "));
  for (byte i=0; i<reader.uid.size; ++i) {
    byte b = reader.uid.uidByte[i];
    if (b < 16) Serial.print('0');
    Serial.print(b,HEX);
  }
  Serial.println();
  reader.PICC_HaltA();
}

void command(char *line) {
  if (!strcmp(line,"TAGUID")) { scanUid(); return; }
  if (!strcmp(line,"STOP")) { finish(false); return; }
  if (!strcmp(line,"KEEP")) { if (running) lastKeep=millis(); return; }
  // TEST1 accepts only a frame ID. Channel and duration are fixed by the Uno.
  bool test = !strncmp(line,"TEST1 ",6);
  if ((!test && strncmp(line,"PULSE ",6)) || !frame || running || used) return;
  unsigned long fields[3] = {0,1,1000};
  byte count = test ? 1 : 3;
  char *p = line + 6;
  for (byte i = 0; i < count; i++) {
    fields[i] = 0;
    if (*p < '0' || *p > '9') return;
    do {
      fields[i] = fields[i] * 10 + *p++ - '0';
      if (fields[i] > 65535UL) return;
    } while (*p >= '0' && *p <= '9');
    if (*p != (i+1 < count ? ' ' : '\0')) return;
    p++;
  }
  if (fields[0] != frame || fields[1] < 1 || fields[1] > 4 || fields[2] < 200 || fields[2] > 2000) return;
  used = true;
  byte i = fields[1] - 1;
  if (!permitted || !wet() || cooldown(i)) return;
  if (!test && (!valid(raw[i]) || !valid(analogRead(A0+i)))) return;
  manual=test;
  permitted=false;
  token=frame;
  pulseMs=fields[2];
  started[i]=lastKeep=millis();
  dosed[i]=true;
  running=i+1;
  digitalWrite(pump[i],LOW);
}

void loop() {
  wdt_reset();
  unsigned long now=millis();
  if (!wet()) permitted=false;
  if (running) {
    byte i=running-1;
    if (!wet() || now-lastKeep>=750 || (!manual && !valid(analogRead(A0+i)))) finish(false);
    else if (now-started[i]>=pulseMs) finish(true);
  }
  if (now-lastFrame>=250) { lastFrame=now; report(); }
  static char line[26];
  static byte len = 0;
  if (Serial.available()) {
    char ch = Serial.read();
    if (ch == '\n') {
      if (len < sizeof(line)) { line[len] = 0; command(line); }
      len = 0;
    } else if (ch < 32 || ch > 126) len = sizeof(line);
    else if (len < sizeof(line)) line[len++] = ch;
  }
}
