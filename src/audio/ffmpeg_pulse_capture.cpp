#include "audio/ffmpeg_pulse_capture.h"

#include <cerrno>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <memory>
#include <utility>

#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <spawn.h>
#include <sys/wait.h>
#include <unistd.h>

namespace DigitalHuman::Audio {
namespace {

// Called from a PCM callback, stop() can request cancellation but cannot join itself.
thread_local FFmpegPulseCapture* current_capture = nullptr;

// The worker owns the read end and child together. A failed thread launch
// destroys this same object in the caller, so no second close path is needed.
struct CaptureChild {
    int read_fd = -1;
    pid_t pid = -1;

    CaptureChild() = default;
    CaptureChild(const CaptureChild&) = delete;
    CaptureChild& operator=(const CaptureChild&) = delete;

    int launch(const std::string& source, int rate) {
        std::vector<std::string> args{
            "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "warning",
            "-f", "pulse", "-i", source, "-af", "volume=-4dB", "-ar",
            std::to_string(rate), "-ac", "1", "-f", "s16le", "-"
        };
        std::vector<char*> argv;
        for (auto& arg : args) argv.push_back(arg.data());
        argv.push_back(nullptr);

        int ends[2];
        if (pipe2(ends, O_CLOEXEC) < 0) return errno;
        read_fd = ends[0];
        posix_spawn_file_actions_t actions;
        int rc = posix_spawn_file_actions_init(&actions);
        if (!rc) {
            // Both original ends are close-on-exec. Only stdout survives.
            rc = posix_spawn_file_actions_adddup2(&actions, ends[1], STDOUT_FILENO);
            if (!rc) {
                pid_t child;
                rc = posix_spawnp(&child, argv[0], &actions, nullptr, argv.data(), environ);
                if (!rc) pid = child;
            }
            posix_spawn_file_actions_destroy(&actions);
        }
        close(ends[1]);
        return rc;
    }

    bool reap(int options) const {
        pid_t result;
        do {
            result = waitpid(pid, nullptr, options);
        } while (result < 0 && errno == EINTR);
        return result != 0;
    }

    ~CaptureChild() {
        if (read_fd >= 0) close(read_fd);
        if (pid <= 0 || reap(WNOHANG)) return;
        kill(pid, SIGTERM);
        for (int attempt = 0; attempt < 20; ++attempt) {
            std::this_thread::sleep_for(std::chrono::milliseconds(10));
            if (reap(WNOHANG)) return;
        }
        kill(pid, SIGKILL);
        reap(0);
    }
};

} // namespace

FFmpegPulseCapture::FFmpegPulseCapture(const std::string& source_name, int sample_rate,
                                       int chunk_samples, PcmCallback cb)
    : source_name_(source_name), sample_rate_(sample_rate),
      chunk_samples_(chunk_samples), callback_(std::move(cb)) {}

FFmpegPulseCapture::~FFmpegPulseCapture() { stop(); }

bool FFmpegPulseCapture::start() {
    if (current_capture == this) return running_.load();
    std::lock_guard<std::mutex> lock(lifecycle_mtx_);
    if (running_.load()) return true;
    if (worker_.joinable()) worker_.join(); // Natural EOF on the previous run.
    if (sample_rate_ <= 0 || chunk_samples_ <= 0 || source_name_.find('\0') != std::string::npos) {
        return false;
    }

    auto child = std::make_unique<CaptureChild>();
    if (int rc = child->launch(source_name_, sample_rate_)) {
        std::fprintf(stderr, "[FFmpegPulseCapture] launch: %s\n", std::strerror(rc));
        return false;
    }
    running_.store(true);
    try {
        worker_ = std::thread([this, child = std::move(child)]() mutable {
            current_capture = this;
            try {
                captureLoop(child->read_fd);
            } catch (...) {
                std::fprintf(stderr, "[FFmpegPulseCapture] capture or callback failed\n");
            }
            child.reset();
            current_capture = nullptr;
            running_.store(false);
        });
    } catch (const std::exception& e) {
        running_.store(false);
        std::fprintf(stderr, "[FFmpegPulseCapture] worker: %s\n", e.what());
        return false;
    }
    return true;
}

void FFmpegPulseCapture::stop() {
    if (current_capture == this) {
        running_.store(false);
        return;
    }
    std::lock_guard<std::mutex> lock(lifecycle_mtx_);
    running_.store(false);
    if (worker_.joinable()) worker_.join();
}

void FFmpegPulseCapture::captureLoop(int read_fd) {
    std::vector<unsigned char> bytes(static_cast<size_t>(chunk_samples_) * 2);
    std::vector<float> samples(chunk_samples_);
    uint64_t total_samples = 0;
    size_t used = 0;
    pollfd input{read_fd, POLLIN, 0};

    while (running_.load()) {
        const int ready = poll(&input, 1, 50);
        if (ready < 0 && errno == EINTR) continue;
        if (ready < 0 || (input.revents & POLLNVAL)) break;
        if (!ready) continue;

        // A read may split a signed 16-bit sample. Keep the partial bytes
        // until a whole chunk is available, or emit the final samples on EOF.
        const ssize_t count = read(read_fd, bytes.data() + used, bytes.size() - used);
        if (count < 0 && errno == EINTR) continue;
        if (count < 0 || !running_.load()) break;
        used += static_cast<size_t>(count);
        if (count && used < bytes.size()) continue;
        if (used < 2) break;
        samples.resize(used / 2);
        for (size_t i = 0; i < samples.size(); ++i) {
            const int bits = bytes[2 * i] | (bytes[2 * i + 1] << 8);
            samples[i] = static_cast<float>(bits >= 32768 ? bits - 65536 : bits) / 32768.0f;
        }
        const double pts_ms = static_cast<double>(total_samples) * 1000.0 / sample_rate_;
        if (callback_) callback_(samples, pts_ms);
        total_samples += samples.size();
        used = 0;
        if (!count) break;
    }
}

} // namespace DigitalHuman::Audio
