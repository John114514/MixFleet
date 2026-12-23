#include <jni.h>
#include <dlfcn.h>
#include <android/log.h>
#include <cstring>
#include <string>
#include <vector>

// Prototype JNI boundary: delegates to a bundled FFmpegKit-compatible library when present.
// Issue #10 decides the final Android FFmpeg distribution and hard-wires its entry point.
typedef int (*ffmpeg_exec_fn)(int argc, char **argv, char *out_buf, int out_cap);

extern "C" JNIEXPORT jstring JNICALL
Java_com_mixfleet_probe_b_android_FfmpegJniAdapter_execute(JNIEnv *env, jobject, jobjectArray argv) {
    void *handle = dlopen("libffmpegkit.so", RTLD_NOW);
    if (!handle) {
        const char *err = dlerror();
        __android_log_print(ANDROID_LOG_ERROR, "mixfleet-probe-b", "dlopen libffmpegkit.so failed: %s", err ? err : "unknown");
        return env->NewStringUTF("JNI_BRIDGE_MISSING_FFMPEG_LIB");
    }
    auto fn = reinterpret_cast<ffmpeg_exec_fn>(dlsym(handle, "ffmpegkit_execute"));
    if (!fn) {
        dlclose(handle);
        return env->NewStringUTF("JNI_BRIDGE_MISSING_FFMPEG_ENTRY");
    }
    std::vector<std::string> args;
    jsize n = env->GetArrayLength(argv);
    for (jsize i = 0; i < n; ++i) {
        jstring js = static_cast<jstring>(env->GetObjectArrayElement(argv, i));
        const char *c = env->GetStringUTFChars(js, nullptr);
        args.emplace_back(c ? c : "");
        env->ReleaseStringUTFChars(js, c);
    }
    std::vector<char *> cargs;
    for (auto &a : args) cargs.push_back(const_cast<char *>(a.c_str()));
    std::string buffer(8192, '\0');
    int rc = fn(static_cast<int>(cargs.size()), cargs.data(), buffer.data(), static_cast<int>(buffer.size()));
    dlclose(handle);
    buffer.resize(strnlen(buffer.c_str(), buffer.size()));
    std::string result = std::to_string(rc) + ":" + buffer;
    return env->NewStringUTF(result.c_str());
}
