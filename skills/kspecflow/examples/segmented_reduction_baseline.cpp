#define KS_PARAMETERS "block_size"
#include "portable.hpp"

#if defined(KS_CUDA) || defined(KS_HIP)
KS_DEVICE void reduction_serial(const float *a, const std::int64_t *offsets, float *out, int groups) {
    const int segment = blockIdx.x * blockDim.x + threadIdx.x;
    if (segment >= groups) return;
    float sum = 0.0f;
    for (std::int64_t i = offsets[segment]; i < offsets[segment + 1]; ++i) sum += a[i];
    out[segment] = sum;
}
#endif

void ks_compute(KsContext &c, int block_size, int) {
    if (block_size != 64 && block_size != 128 && block_size != 256)
        throw std::runtime_error("block_size must be 64, 128 or 256");
#if defined(KS_CUDA) || defined(KS_HIP)
    reduction_serial<<<(c.groups + block_size - 1) / block_size, block_size>>>(
        c.a, c.offsets, c.output, c.groups);
#else
    for (int base = 0; base < c.groups; base += block_size)
        for (int segment = base; segment < std::min(c.groups, base + block_size); ++segment) {
            float sum = 0.0f;
            for (std::int64_t i = c.offsets[segment]; i < c.offsets[segment + 1]; ++i) sum += c.a[i];
            c.output[segment] = sum;
        }
#endif
}
