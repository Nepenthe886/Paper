# run_all.sh summary

Generated: 2026-12-03 15:39:46 +0800

| test | status | detail |
|---|---|---|
| ops_test(9 cases) | PASS | 9 checks, atol=1e-6 |
| enc_vitl_256 | PASS | exit=0; 27 tensors, worst max|d|=0.000e+00, worst cos=1.000000000, failed=0 |
| enc_vitl_128in | PASS | exit=0; 27 tensors, worst max|d|=0.000e+00, worst cos=1.000000000, failed=0 |
| enc_vitl_masked | PASS | exit=0; 1 tensors, worst max|d|=0.000e+00, worst cos=1.000000000, failed=0 |
| enc_vitl_small_layers | PASS | exit=0; 27 tensors, worst max|d|=0.000e+00, worst cos=1.000000000, failed=0 |
| enc_vitl_bf16 | PASS | exit=0; 1 tensors, worst max|d|=0.000e+00, worst cos=1.000000000, failed=0 |
| enc_vitg_256 | PASS | exit=0; 1 tensors, worst max|d|=0.000e+00, worst cos=1.000000000, failed=0 |
| enc_vitg_384_16f | PASS | exit=0; 1 tensors, worst max|d|=0.000e+00, worst cos=1.000000000, failed=0 |
| enc_vitg_64f_256 | PASS | exit=0; 1 tensors, worst max|d|=0.000e+00, worst cos=1.000000000, failed=0 |
| enc_vitl_real | PASS | exit=0; 27 tensors, worst max|d|=0.000e+00, worst cos=1.000000000, failed=0 |
| pred_vitl | PASS | exit=0; 16 tensors, worst max|d|=0.000e+00, worst cos=1.000000000, failed=0 |
| pred_vitl_real | PASS | exit=0; 16 tensors, worst max|d|=0.000e+00, worst cos=1.000000000, failed=0 |
| ac_layers | PASS | exit=0; 33 tensors, worst max|d|=0.000e+00, worst cos=1.000000000, failed=0 |
| ac_vitg | PASS | exit=0; 6 tensors, worst max|d|=0.000e+00, worst cos=1.000000000, failed=0 |
| ac_npz_end_to_end | PASS | exit=0; 33 tensors, worst max|d|=0.000e+00, worst cos=1.000000000, failed=0 |
| shape:vitl_b1_t16_256 | PASS | shapes=out[1, 2048, 1024] finite=yes |
| shape:vitl_b2_t16_256 | PASS | shapes=out[2, 2048, 1024] finite=yes |
| shape:vitl_b2_t8_256 | PASS | shapes=out[2, 1024, 1024] finite=yes |
| shape:vitl_b1_t16_384 | PASS | shapes=out[1, 4608, 1024] finite=yes |
| shape:vitl_b1_t16_256_bf16 | PASS | shapes=out[1, 2048, 1024] finite=yes |
| shape:vitl_video_mp4 | PASS | shapes=out[1, 2048, 1024] finite=yes |
| shape:vitg_b1_t16_256 | PASS | shapes=out[1, 2048, 1408] finite=yes |
| shape:vitg_b1_t16_256_bf16 | PASS | shapes=out[1, 2048, 1408] finite=yes |
| shape:vitg_b1_t16_384 | SKIP | heavy (use --heavy) |
| shape:vitg_b1_t64_256 | SKIP | heavy (use --heavy); expected >10 min / high RAM |
| shape:vitg_b1_t64_384 | SKIP | heavy (use --heavy); expected >10 min on CPU |
| shape:ac_b1_t8_256 | PASS | shapes=h[1, 2048, 1408] h_norm[1, 2048, 1408] pred[1, 1792, 1408] pred_norm[1, 1792, 1408] pred_next[1, 256, 1408] loss_l1[1] finite=yes |
| shape:ac_b4_t8_256 | PASS | shapes=h[4, 2048, 1408] h_norm[4, 2048, 1408] pred[4, 1792, 1408] pred_norm[4, 1792, 1408] pred_next[4, 256, 1408] loss_l1[1] finite=yes |
| audit:enc_vitl_256 | PASS | checked 27 tensor(s): 27 OK, 0 FAIL, 0 ERROR; worst max|d|=0.000e+00 worst cos=1.000000000000; cpp_exit=0 |
| audit:enc_vitl_small_layers | PASS | checked 27 tensor(s): 27 OK, 0 FAIL, 0 ERROR; worst max|d|=0.000e+00 worst cos=1.000000000000; cpp_exit=0 |
| audit:enc_vitl_128in | PASS | checked 27 tensor(s): 27 OK, 0 FAIL, 0 ERROR; worst max|d|=0.000e+00 worst cos=1.000000000000; cpp_exit=0 |
| audit:enc_vitl_bf16 | PASS | checked 1 tensor(s): 1 OK, 0 FAIL, 0 ERROR; worst max|d|=0.000e+00 worst cos=1.000000000000; cpp_exit=0 |
| audit:enc_vitg_256 | PASS | checked 1 tensor(s): 1 OK, 0 FAIL, 0 ERROR; worst max|d|=0.000e+00 worst cos=1.000000000000; cpp_exit=0 |
| audit:pred_vitl | PASS | checked 16 tensor(s): 16 OK, 0 FAIL, 0 ERROR; worst max|d|=0.000e+00 worst cos=1.000000000000; cpp_exit=0 |
| audit:ac_layers | PASS | checked 33 tensor(s): 33 OK, 0 FAIL, 0 ERROR; worst max|d|=0.000e+00 worst cos=1.000000000000; cpp_exit=0 |
| audit:ac_vitg | PASS | checked 6 tensor(s): 6 OK, 0 FAIL, 0 ERROR; worst max|d|=0.000e+00 worst cos=1.000000000000; cpp_exit=0 |
