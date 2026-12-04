#define KS_PARAMETERS "block_size,items_per_thread"
#include "portable.hpp"

#if defined(KS_CUDA) || defined(KS_HIP)
KS_DEVICE void reduction_parallel(const float *a, const std::int64_t *offsets, float *out, int items) {
    extern __shared__ float partial[];
    const int segment = blockIdx.x;
    const std::int64_t start = offsets[segment];
    const std::int64_t end = offsets[segment + 1];
    float sum = 0.0f;
    for (std::int64_t base = start + threadIdx.x; base < end; base += blockDim.x * items) {
        for (int item = 0; item < items; ++item) {
            const std::int64_t index = base + item * blockDim.x;
            if (index < end) sum += a[index];
        }
    }
    partial[threadIdx.x] = sum;
    __syncthreads();
    for (int stride = blockDim.x / 2; stride > 0; stride /= 2) {
        if (threadIdx.x < stride) partial[threadIdx.x] += partial[threadIdx.x + stride];
        __syncthreads();
    }
    if (threadIdx.x == 0) out[segment] = partial[0];
}
#endif

void ks_compute(KsContext &c, int block_size, int items) {
    if ((block_size != 64 && block_size != 128 && block_size != 256) || (items != 1 && items != 4))
        throw std::runtime_error("invalid reduction configuration");
#if defined(KS_CUDA) || defined(KS_HIP)
    reduction_parallel<<<c.groups, block_size, block_size * sizeof(float)>>>(
        c.a, c.offsets, c.output, items);
#else
    for (int segment = 0; segment < c.groups; ++segment) {
        float sum = 0.0f;
        const auto start = c.offsets[segment];
        const auto end = c.offsets[segment + 1];
        for (std::int64_t base = start; base < end; base += block_size * items) {
            float partial[4] = {0.0f, 0.0f, 0.0f, 0.0f};
            for (int item = 0; item < items; ++item)
                for (std::int64_t i = base + item * block_size; i < std::min(end, base + (item + 1) * block_size); ++i)
                    partial[item] += c.a[i];
            for (int item = 0; item < items; ++item) sum += partial[item];
        }
        c.output[segment] = sum;
    }
#endif
}
