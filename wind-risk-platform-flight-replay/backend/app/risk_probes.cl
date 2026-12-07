#pragma OPENCL EXTENSION cl_khr_fp64 : enable
#pragma OPENCL FP_CONTRACT OFF

double normalized(double x, double low, double high) {
    return high <= low ? (double)(x >= low) : clamp((x-low)/(high-low), 0., 1.);
}

__kernel void evaluate(__global const double *u, __global const double *v,
                       __global const int4 *indices, __global const double *alpha,
                       double east, double north, double safe, double limit,
                       double beta, double exposure, double head, double cross,
                       __global double *result) {
    size_t i = get_global_id(0);
    int4 cell = indices[i];  // Primary/neighbour in the first and second raw frame.
    double3 values = (double3)(NAN);
    if (cell.x >= 0) {
        double4 wind = (double4)(u[cell.x], v[cell.x], u[cell.y], v[cell.y]);
        if (alpha[i] != 0.) {
            double4 next = (double4)(u[cell.z], v[cell.z], u[cell.w], v[cell.w]);
            wind += alpha[i] * (next-wind);
        }
        double speed = hypot(wind.x, wind.y);
        double delta = hypot(wind.x-wind.z, wind.y-wind.w);
        double level = normalized(speed, 0., limit);
        double preference = beta*normalized(speed, safe, limit) + exposure*level*level
            + head*fmax(0., -(wind.x*east + wind.y*north))
            + cross*normalized(fabs(wind.x*north - wind.y*east), 0., limit);
        values = (double3)(speed, delta, preference);
    }
    vstore3(values, i, result);
}
