# V-JEPA2 C++ CPU benchmark matrix

Generated: 2026-12-03 14:50:56  |  host: AMD Ryzen 7 7800X3D (8C/16T), CPU-only, 16 threads, peak RSS via `/usr/bin/time -v`

| label | status | wall (s) | peak RSS (MB) | CPU % | tokens/s | exit | note |
|---|---|---|---|---|---|---|---|
| ops_test_9cases | PASS | 0.25 | 114 | 112 | - | 0 |  |
| enc_vitl_b1_t16_256 | PASS | 4.15 | 1582 | 661 | 494 | 0 |  |
| enc_vitl_b2_t16_256 | PASS | 7.11 | 1779 | 687 | 576 | 0 |  |
| enc_vitl_b1_t64_256 | PASS | 21.36 | 2010 | 705 | 384 | 0 |  |
| enc_vitl_b1_t16_384 | PASS | 9.31 | 1834 | 699 | 495 | 0 |  |
| enc_vitl_b1_t16_256_bf16 | PASS | 2.42 | 1097 | 696 | 846 | 0 |  |
| enc_vitg_b1_t16_256 | PASS | 13.45 | 4468 | 551 | 152 | 0 |  |
| enc_vitg_b1_t16_384 | PASS | 29.41 | 4864 | 621 | 157 | 0 |  |
| enc_vitg_b1_t64_256 | PASS | 59.26 | 4898 | 669 | 138 | 0 |  |
| enc_vitg_b1_t64_384 | SKIP | - | - | - | - | - | expected >10 min on CPU (8192 tokens at seq 18432, 22 heads): task allows SKIP |
| pred_vitl | PASS | 1.01 | 385 | 663 | 2028 | 0 |  |
| ac_vitg_8f_teacher_forcing | PASS | 16.15 | 5694 | 553 | 112 | 0 |  |
| ac_layers_t2 | PASS | 6.29 | 5857 | 465 | 41 | 0 |  |
| ac_b4_t8_256 | PASS | 48.90 | 6247 | 649 | 148 | 0 |  |
| video_encode_vitl_16f_256 | PASS | 3.79 | 1592 | 692 | 540 | 0 |  |
