#define KS_PARAMETERS "tile"
#include "portable.hpp"

#if defined(KS_CUDA) || defined(KS_HIP)
template<int Tile>
KS_DEVICE void gemm_tiled(const float *a, const float *b, const std::int64_t *offsets,
                         float *out, int n, int k) {
    __shared__ float a_tile[Tile][Tile];
    __shared__ float b_tile[Tile][Tile];
    const int expert = blockIdx.z;
    const int start = static_cast<int>(offsets[expert]);
    const int end = static_cast<int>(offsets[expert + 1]);
    const int row = start + blockIdx.y * Tile + threadIdx.y;
    const int column = blockIdx.x * Tile + threadIdx.x;
    float sum = 0.0f;
    for (int base = 0; base < k; base += Tile) {
        const int a_inner = base + threadIdx.x;
        const int b_inner = base + threadIdx.y;
        a_tile[threadIdx.y][threadIdx.x] = row < end && a_inner < k ? a[row * k + a_inner] : 0.0f;
        b_tile[threadIdx.y][threadIdx.x] = column < n && b_inner < k ? b[(expert * n + column) * k + b_inner] : 0.0f;
        __syncthreads();
        for (int inner = 0; inner < Tile; ++inner)
            sum += a_tile[threadIdx.y][inner] * b_tile[inner][threadIdx.x];
        __syncthreads();
    }
    if (row < end && column < n) out[row * n + column] = sum;
}

template<int Tile>
void launch_tiled(KsContext &c, int maximum) {
    const dim3 block(Tile, Tile);
    const dim3 grid((c.n + Tile - 1) / Tile, (maximum + Tile - 1) / Tile, c.groups);
    gemm_tiled<Tile><<<grid, block>>>(c.a, c.b, c.offsets, c.output, c.n, c.k);
}
#endif

void ks_compute(KsContext &c, int tile, int) {
    if (tile != 8 && tile != 16 && tile != 32)
        throw std::runtime_error("tile must be 8, 16 or 32");
    int maximum = 0;
    for (int expert = 0; expert < c.groups; ++expert)
        maximum = std::max(maximum, static_cast<int>(c.host_offsets[expert + 1] - c.host_offsets[expert]));
    if (!maximum) return;
#if defined(KS_CUDA) || defined(KS_HIP)
    if (tile == 8) launch_tiled<8>(c, maximum);
    else if (tile == 16) launch_tiled<16>(c, maximum);
    else launch_tiled<32>(c, maximum);
#else
    for (int expert = 0; expert < c.groups; ++expert) {
        const int start = static_cast<int>(c.offsets[expert]);
        const int end = static_cast<int>(c.offsets[expert + 1]);
        for (int row_base = start; row_base < end; row_base += tile) {
            for (int col_base = 0; col_base < c.n; col_base += tile) {
                for (int row = row_base; row < std::min(end, row_base + tile); ++row) {
                    for (int col = col_base; col < std::min(c.n, col_base + tile); ++col) {
                        const float *a_row = c.a + row * c.k;
                        const float *b_row = c.b + (expert * c.n + col) * c.k;
                        float sum0 = 0.0f, sum1 = 0.0f, sum2 = 0.0f, sum3 = 0.0f;
                        int inner = 0;
                        for (; inner + 3 < c.k; inner += 4) {
                            sum0 += a_row[inner] * b_row[inner];
                            sum1 += a_row[inner + 1] * b_row[inner + 1];
                            sum2 += a_row[inner + 2] * b_row[inner + 2];
                            sum3 += a_row[inner + 3] * b_row[inner + 3];
                        }
                        float sum = (sum0 + sum1) + (sum2 + sum3);
                        for (; inner < c.k; ++inner) sum += a_row[inner] * b_row[inner];
                        c.output[row * c.n + col] = sum;
                    }
                }
            }
        }
    }
#endif
}
