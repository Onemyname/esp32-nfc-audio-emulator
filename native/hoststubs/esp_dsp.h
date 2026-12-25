#pragma once
#include "esp_compat.h"
// Biquad helpers of esp-dsp in plain C++; the FFT entry points are present but do nothing.
esp_err_t dsps_biquad_gen_lpf_f32(float *coeffs, float f, float qFactor);
esp_err_t dsps_biquad_gen_hpf_f32(float *coeffs, float f, float qFactor);
esp_err_t dsps_biquad_gen_peakingEQ_f32(float *coeffs, float f, float qFactor);
esp_err_t dsps_biquad_gen_lowShelf_f32(float *coeffs, float f, float gain, float qFactor);
esp_err_t dsps_biquad_gen_highShelf_f32(float *coeffs, float f, float gain, float qFactor);
esp_err_t dsps_biquad_f32(const float *input, float *output, int len, float *coef, float *w);
esp_err_t dsps_biquad_sf32(const float *input, float *output, int len, float *coef, float *w);
esp_err_t dsps_fft2r_init_fc32(float *table, int size);
esp_err_t dsps_fft2r_fc32(float *data, int n);
esp_err_t dsps_bit_rev_fc32(float *data, int n);
esp_err_t dsps_cplx2reC_fc32(float *data, int n);
esp_err_t dsps_cplx2re_fc32(float *data, int n);
