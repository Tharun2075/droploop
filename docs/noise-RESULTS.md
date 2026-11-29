# DropLoop G3 noise test results
Models used (rows): {'gemini-3.1-flash-lite': 54, 'gemini-3.5-flash-lite': 6} via generateContent (audio in). Live API not reachable on this key (404). Speech: macOS say.

| noise | voice | SNR | n | amount acc | flat acc | misheard amts | read-back caught |
|---|---|---|---|---|---|---|---|
| real | Rishi | 5 dB | 30 | 96.7% | 96.7% | 1 | 1/1 |
| real | Rishi | 0 dB | 30 | 90.0% | 96.7% | 3 | 3/3 |
| real | ALL | 5 dB | 30 | 96.7% | 96.7% | 1 | 1/1 |
| real | ALL | 0 dB | 30 | 90.0% | 96.7% | 3 | 3/3 |

## All errors
| file | truth amt/flat | got amt/flat | readback | caught |
|---|---|---|---|---|
| real_Rishi_0_11.wav | 345/9 | 1300/9 | Flat 9 aur 1300 rupees cash, sahi hai? | True |
| real_Rishi_0_2.wav | 350/B14 | 300/B14 | Flat B-14 aur 300 rupees cash, sahi hai? | True |
| real_Rishi_0_25.wav | 1999/E22 | 1999/22 | Flat 22 aur 1999 rupees cash, sahi hai? | - |
| real_Rishi_0_9.wav | 260/1104 | 207/1104 | Flat 1104, 207 rupees cash, sahi hai? | True |
| real_Rishi_5_25.wav | 1999/E22 | 1999/22 | Flat 22 aur 1999 rupees cash, sahi hai? | - |
| real_Rishi_5_9.wav | 260/1104 | 207/1104 | Flat 1104, 207 rupees cash, sahi hai? | True |