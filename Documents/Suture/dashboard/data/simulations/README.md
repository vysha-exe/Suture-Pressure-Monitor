# Simulated Suture Force Data

This folder contains **synthetic suture sessions** generated from real pressure-sensor recordings. The data models what a surgeon's force profile might look like when tying a knot and pulling the loose end to seat the final throw.

These files are for **training, demonstration, and analysis** — they are not live recordings from the Arduino.

---

## What the simulation represents

A typical suture knot sequence has three moments that matter for force feedback:

| Moment | What the surgeon is doing | Why force matters |
|--------|---------------------------|-------------------|
| **Suture start** | Session begins; instrument at rest | Establishes baseline — force should stay low |
| **Surgeon's knot** | Wrapping and tightening the knot (two throws + seating) | Moderate, controlled force to form the knot |
| **Final tie** | Pulling the **loose end** to lock the knot | **Critical pull** — too little and the knot slips; too much risks tissue damage |

The simulation walks through all three, then shows force dropping as the surgeon releases.

---

## How the data was built

The script `dashboard/simulate_suture.py`:

1. **Reads your real session CSVs** from `dashboard/data/sutures/`
2. **Extracts a profile** of how your sensor behaves at rest vs. under pull (mean, variability, sample rate)
3. **Builds five scripted scenarios** using bell-shaped force curves shaped like your recorded pulls
4. **Saves CSV + PNG** for each scenario, plus a comparison plot

Current source recordings:

- `suture_20260623_220255.csv`
- `suture_20260623_222124.csv`

Derived profile (from those files):

| Metric | Value | Meaning |
|--------|-------|---------|
| Rest mean | ~11 | Typical pressure when little or no force is applied |
| Rest std | ~13 | Natural noise at rest |
| Pull mean | ~299 | Typical pressure during hard pulls in your recordings |
| Pull std | ~48 | Variability during pulls |

---

## Pressure units and thresholds

- **Units:** Pressure index **0–375** (from `375 − analogRead(A0)` on the Arduino)
- **Not SI units** — these are relative force indices on your sensor scale, not Pascals or Newtons
- **Target range (good):** **100–200**
- **Too low:** below 100
- **Too high:** above 200

These match the live dashboard and `sketch_jun22a.ino` thresholds.

---

## Files in this folder

### Per-scenario files

| File | Scenario |
|------|----------|
| `correct.csv` / `correct.png` | Good knot and good final pull |
| `too_low.csv` / `too_low.png` | Final pull too weak |
| `too_high.csv` / `too_high.png` | Final pull too strong |
| `good_knot_weak_final.csv` / `.png` | Knot OK, final pull too weak |
| `good_knot_high_final.csv` / `.png` | Knot OK, final pull too strong |

### Summary files

| File | Contents |
|------|----------|
| `all_scenarios_comparison.png` | All five force curves stacked for side-by-side review |
| `simulation_summary.json` | Peak forces, zones, and file paths for each scenario |

---

## How to read the plots

Each PNG shows **pressure (Y)** vs **time in seconds (X)**.

**Shaded regions (left to right):**

1. **Baseline (0–5 s)** — Rest period; force should stay **0–20** (matches the live dashboard baseline phase)
2. **Positioning** — Light handling before the knot
3. **Surgeon's knot** — Two smaller throws, then the main knot peak
4. **Settle** — Brief pause after the knot
5. **Final pull** — Pull on the loose end; **this is the main evaluation point**
6. **Release** — Force returns toward rest

**Lines:**

- **Blue dashed (100)** — Low threshold
- **Red dashed (200)** — High threshold
- **Green band** — Target “good” zone

**Markers:**

- **Purple — Suture start** — Force at session start
- **Orange — Surgeon's knot** — Peak force while tying the knot
- **Green or red — Final tie** — Peak force on the final pull (green = good, red = out of range)

---

## How to read the CSV files

Each CSV has a short header, then time-series rows:

```text
elapsed_s, pressure, phase, zone
```

| Column | Description |
|--------|-------------|
| `elapsed_s` | Seconds since the simulated session started |
| `pressure` | Simulated pressure reading (0–375) |
| `phase` | `baseline`, `positioning`, `surgeon_knot`, `settle`, `final_pull`, or `release` |
| `zone` | `too_low`, `good`, or `too_high` based on thresholds 100 / 200 |

The header rows also list the scenario name, description, and target knot/final peaks.

---

## The five scenarios (latest run)

| Scenario | Knot peak | Final pull | Final result |
|----------|-----------|------------|--------------|
| Correct technique | 151 | 162 | Good |
| Too little force | 139 | 65 | Too low |
| Too much force | 163 | 321 | Too high |
| Good knot, weak final pull | 178 | 85 | Too low |
| Good knot, excessive final pull | 171 | 341 | Too high |

**Takeaway:** The **final pull** is what determines pass/fail for seating the knot. A surgeon can tie an acceptable knot but still fail by pulling too lightly or too hard on the loose end — scenarios 4 and 5 show that.

---

## Regenerating the data

From the project root:

```powershell
pip install matplotlib numpy
python dashboard/simulate_suture.py
```

New CSVs and PNGs overwrite the files in this folder. If you add more real suture sessions to `dashboard/data/sutures/`, the script will use them to refine the rest/pull profile automatically.

---

## Simulated vs. live data

| | Live dashboard | This folder |
|--|----------------|-------------|
| **Source** | Arduino on A0 in real time | Python model from past recordings |
| **Purpose** | Training feedback during practice | Examples, reports, algorithm testing |
| **Timing** | Irregular, human-driven | Fixed ~38 s scripted timeline |
| **Noise** | Real sensor + environment | Statistical match to your recordings |

Use live data for actual practice; use simulated data to explain expected curves, compare techniques, or test downstream tools without hardware connected.
