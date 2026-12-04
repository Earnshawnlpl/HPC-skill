#define KS_PARAMETERS "block_size"
#include "portable.hpp"

#if defined(KS_CUDA) || defined(KS_HIP)
KS_DEVICE void gemm_naive(const float *a, const float *b, const std::int64_t *offsets,
                         float *out, int groups, int total, int n, int k) {
    const int element = blockIdx.x * blockDim.x + threadIdx.x;
    if (element >= total * n) return;
    const int row = element / n;
    const int column = element % n;
    int expert = 0;
    while (expert + 1 < groups && row >= offsets[expert + 1]) ++expert;
    float sum = 0.0f;
    for (int inner = 0; inner < k; ++inner)
        sum += a[row * k + inner] * b[(expert * n + column) * k + inner];
    out[element] = sum;
}
#endif

void ks_compute(KsContext &c, int block_size, int) {
    if (block_size != 64 && block_size != 128 && block_size != 256)
        throw std::runtime_error("baseline block_size must be 64, 128 or 256");
#if defined(KS_CUDA) || defined(KS_HIP)
    if (c.total * c.n)
        gemm_naive<<<(c.total * c.n + block_size - 1) / block_size, block_size>>>(
            c.a, c.b, c.offsets, c.output, c.groups, c.total, c.n, c.k);
#else
    const int elements = c.total * c.n;
    for (int base = 0; base < elements; base += block_size) {
        for (int element = base; element < std::min(elements, base + block_size); ++element) {
            const int row = element / c.n;
            const int column = element % c.n;
            int expert = 0;
            while (expert + 1 < c.groups && row >= c.offsets[expert + 1]) ++expert;
            float sum = 0.0f;
            for (int inner = 0; inner < c.k; ++inner)
                sum += c.a[row * c.k + inner] * c.b[(expert * c.n + column) * c.k + inner];
            c.output[element] = sum;
        }
    }
#endif
}
