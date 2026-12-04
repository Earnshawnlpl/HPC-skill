#pragma once

#include <algorithm>
#include <cstdint>
#include <cstring>
#include <stdexcept>
#include <string>
#include <vector>

#if defined(KS_CUDA)
#include <cuda_runtime.h>
#define KS_DEVICE __global__
using KsError = cudaError_t;
inline void ks_check(KsError error) {
    if (error != cudaSuccess) throw std::runtime_error(cudaGetErrorString(error));
}
#define KS_ALLOC(pointer, bytes) ks_check(cudaMalloc(reinterpret_cast<void **>(&(pointer)), (bytes)))
#define KS_FREE(pointer) ks_check(cudaFree(pointer))
#define KS_TO_DEVICE(destination, source, bytes) ks_check(cudaMemcpy(destination, source, bytes, cudaMemcpyHostToDevice))
#define KS_TO_HOST(destination, source, bytes) ks_check(cudaMemcpy(destination, source, bytes, cudaMemcpyDeviceToHost))
#define KS_SYNC() ks_check(cudaDeviceSynchronize())
#define KS_LAUNCH_CHECK() ks_check(cudaGetLastError())
#elif defined(KS_HIP)
#include <hip/hip_runtime.h>
#define KS_DEVICE __global__
using KsError = hipError_t;
inline void ks_check(KsError error) {
    if (error != hipSuccess) throw std::runtime_error(hipGetErrorString(error));
}
#define KS_ALLOC(pointer, bytes) ks_check(hipMalloc(reinterpret_cast<void **>(&(pointer)), (bytes)))
#define KS_FREE(pointer) ks_check(hipFree(pointer))
#define KS_TO_DEVICE(destination, source, bytes) ks_check(hipMemcpy(destination, source, bytes, hipMemcpyHostToDevice))
#define KS_TO_HOST(destination, source, bytes) ks_check(hipMemcpy(destination, source, bytes, hipMemcpyDeviceToHost))
#define KS_SYNC() ks_check(hipDeviceSynchronize())
#define KS_LAUNCH_CHECK() ks_check(hipGetLastError())
#else
#define KS_DEVICE
#endif

#if defined(_WIN32)
#define KS_EXPORT extern "C" __declspec(dllexport)
#else
#define KS_EXPORT extern "C" __attribute__((visibility("default")))
#endif

struct KsContext {
    int groups;
    int total;
    int n;
    int k;
    int output_size;
    std::vector<float> host_a;
    std::vector<float> host_b;
    std::vector<std::int64_t> host_offsets;
    float *a = nullptr;
    float *b = nullptr;
    std::int64_t *offsets = nullptr;
    float *output = nullptr;

    KsContext(const float *input_a, const float *input_b, const std::int64_t *ptr,
              int e, int m, int width, int inner, bool reduction)
        : groups(e), total(m), n(width), k(inner), output_size(reduction ? e : m * width),
          host_a(input_a, input_a + (reduction ? m : m * inner)),
          host_b(input_b, input_b + (reduction ? 0 : e * width * inner)),
          host_offsets(ptr, ptr + e + 1) {
        if (e < 1 || m < 0 || width < 1 || inner < 1 || ptr[0] != 0 || ptr[e] != m)
            throw std::runtime_error("invalid grouped structure");
        for (int i = 0; i < e; ++i)
            if (ptr[i] > ptr[i + 1]) throw std::runtime_error("decreasing offsets");
#if defined(KS_CUDA) || defined(KS_HIP)
        try {
            if (!host_a.empty()) {
                KS_ALLOC(a, host_a.size() * sizeof(float));
                KS_TO_DEVICE(a, host_a.data(), host_a.size() * sizeof(float));
            }
            if (!host_b.empty()) {
                KS_ALLOC(b, host_b.size() * sizeof(float));
                KS_TO_DEVICE(b, host_b.data(), host_b.size() * sizeof(float));
            }
            KS_ALLOC(offsets, host_offsets.size() * sizeof(std::int64_t));
            KS_TO_DEVICE(offsets, host_offsets.data(), host_offsets.size() * sizeof(std::int64_t));
        } catch (...) {
            release();
            throw;
        }
#else
        a = host_a.data();
        b = host_b.data();
        offsets = host_offsets.data();
#endif
    }

    void allocate_output() {
#if defined(KS_CUDA) || defined(KS_HIP)
        if (output) { KS_FREE(output); output = nullptr; }
        if (output_size) KS_ALLOC(output, static_cast<std::size_t>(output_size) * sizeof(float));
#else
        delete[] output;
        output = output_size ? new float[output_size] : nullptr;
#endif
    }

    void copy_output(float *destination) {
        if (!output_size) return;
#if defined(KS_CUDA) || defined(KS_HIP)
        KS_TO_HOST(destination, output, static_cast<std::size_t>(output_size) * sizeof(float));
#else
        std::copy(output, output + output_size, destination);
#endif
    }

    void release() noexcept {
#if defined(KS_CUDA)
        if (output) cudaFree(output);
        if (offsets) cudaFree(offsets);
        if (b) cudaFree(b);
        if (a) cudaFree(a);
#elif defined(KS_HIP)
        if (output) hipFree(output);
        if (offsets) hipFree(offsets);
        if (b) hipFree(b);
        if (a) hipFree(a);
#else
        delete[] output;
#endif
        output = nullptr;
        offsets = nullptr;
        a = b = nullptr;
    }

    ~KsContext() { release(); }
};

static thread_local std::string ks_error;

// Candidate sources implement this function. Input upload belongs to create,
// while output allocation, the complete launch sequence and sync belong to run.
void ks_compute(KsContext &context, int knob0, int knob1);

KS_EXPORT const char *ks_last_error() { return ks_error.c_str(); }

#ifndef KS_PARAMETERS
#error "Each example implementation must declare its consumed parameter names"
#endif
KS_EXPORT const char *ks_parameters() { return KS_PARAMETERS; }

KS_EXPORT const char *ks_device() {
    static std::string description;
    try {
#if defined(KS_CUDA)
        int index = 0;
        ks_check(cudaGetDevice(&index));
        cudaDeviceProp prop{};
        ks_check(cudaGetDeviceProperties(&prop, index));
        char pci_bus[32]{};
        ks_check(cudaDeviceGetPCIBusId(pci_bus, sizeof(pci_bus), index));
        description = std::string(prop.name) + "|sm_" + std::to_string(prop.major) + std::to_string(prop.minor) + "|pci=" + pci_bus;
#elif defined(KS_HIP)
        int index = 0;
        ks_check(hipGetDevice(&index));
        hipDeviceProp_t prop{};
        ks_check(hipGetDeviceProperties(&prop, index));
        char pci_bus[32]{};
        ks_check(hipDeviceGetPCIBusId(pci_bus, sizeof(pci_bus), index));
        description = std::string(prop.name) + "|" + prop.gcnArchName + "|pci=" + pci_bus;
#else
        description = "cpu|native-c++";
#endif
        return description.c_str();
    } catch (const std::exception &error) {
        ks_error = error.what();
        return nullptr;
    }
}

KS_EXPORT void *ks_create(const float *a, const float *b, const std::int64_t *offsets,
                         int groups, int total, int n, int k, int reduction) {
    try {
        return new KsContext(a, b, offsets, groups, total, n, k, reduction != 0);
    } catch (const std::exception &error) {
        ks_error = error.what();
        return nullptr;
    }
}

KS_EXPORT int ks_run(void *handle, int knob0, int knob1) {
    try {
        auto &context = *static_cast<KsContext *>(handle);
        context.allocate_output();
        ks_compute(context, knob0, knob1);
#if defined(KS_CUDA) || defined(KS_HIP)
        KS_LAUNCH_CHECK();
        KS_SYNC();
#endif
        return 0;
    } catch (const std::exception &error) {
        ks_error = error.what();
        return 1;
    }
}

KS_EXPORT int ks_copy_output(void *handle, float *destination) {
    try {
        static_cast<KsContext *>(handle)->copy_output(destination);
        return 0;
    } catch (const std::exception &error) {
        ks_error = error.what();
        return 1;
    }
}

KS_EXPORT void ks_destroy(void *handle) { delete static_cast<KsContext *>(handle); }
