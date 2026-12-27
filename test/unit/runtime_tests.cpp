#include "audio/audio_buffer.h"
#include "audio/ffmpeg_pulse_capture.h"

#include <atomic>
#include <cerrno>
#include <chrono>
#include <cstdlib>
#include <fstream>
#include <future>
#include <iostream>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>

#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

namespace {
using namespace std::chrono_literals;
using DigitalHuman::Audio::AudioBuffer;
using DigitalHuman::Audio::BufferOverflowStrategy;
using DigitalHuman::Audio::FFmpegPulseCapture;

#define CHECK(expr) do { if (!(expr)) throw std::runtime_error(#expr); } while (false)

void bufferCapacity() {
    bool rejected = false;
    try {
        AudioBuffer zero(0);
    } catch (const std::invalid_argument&) {
        rejected = true;
    }
    CHECK(rejected);
    AudioBuffer buffer(2);
    std::vector<float> samples;
    CHECK(!buffer.pull(samples, 3)); // Cannot ever satisfy this blocking read.
    CHECK(buffer.push({}) == 0);
    CHECK(buffer.push({1, 2, 3}) == 2);
    CHECK(buffer.pull(samples, 2, -1));
    CHECK(samples == std::vector<float>({2, 3}));
}

void bufferWarning() {
    AudioBuffer buffer(2);
    std::vector<size_t> losses;
    buffer.setWarningCallback([&](float fill, size_t lost) {
        CHECK(buffer.size() == 2);
        CHECK(buffer.occupancy() == fill);
        losses.push_back(lost);
    });
    CHECK(buffer.push({1, 2}) == 2);
    CHECK(buffer.push({3}, BufferOverflowStrategy::Drop) == 0);
    CHECK(buffer.push({4, 5, 6}, BufferOverflowStrategy::Overwrite) == 2);
    CHECK(losses == std::vector<size_t>({1, 1, 2}));
    std::vector<float> samples;
    CHECK(buffer.pull(samples, 2, -1));
    CHECK(samples == std::vector<float>({5, 6}));
}

void bufferClear() {
    AudioBuffer buffer(1);
    CHECK(buffer.push({1}) == 1);
    std::promise<void> started;
    auto result = std::async(std::launch::async, [&] {
        started.set_value();
        return buffer.push({2});
    });
    started.get_future().wait();
    CHECK(result.wait_for(50ms) == std::future_status::timeout);
    buffer.clear();
    if (result.wait_for(2s) != std::future_status::ready) {
        // A failing std::async future would otherwise block again on destruction.
        std::cerr << "blocked writer did not wake after clear()\n";
        std::_Exit(1);
    }
    CHECK(result.get() == 1);
    std::vector<float> samples;
    CHECK(buffer.pull(samples, 1, -1) && samples[0] == 2);
}

// Each CTest case runs in a fresh process. Restrict PATH to one private
// directory so a missing fixture can never reach a real microphone.
struct FakeFFmpeg {
    char dir[64] = "/tmp/dh-ffmpeg-test-XXXXXX";
    std::string path;

    FakeFFmpeg() {
        CHECK(mkdtemp(dir));
        path = std::string(dir) + "/ffmpeg";
        CHECK(setenv("PATH", dir, 1) == 0);
    }
    void install(const char* script) {
        std::ofstream file(path);
        file << "#!/bin/sh\nset -eu\n" << script << '\n';
        file.close();
        CHECK(file && chmod(path.c_str(), 0700) == 0);
    }
    ~FakeFFmpeg() {
        unlink(path.c_str());
        rmdir(dir);
    }
};

template<class Predicate>
void await(Predicate ready) {
    auto deadline = std::chrono::steady_clock::now() + 2s;
    while (!ready()) {
        CHECK(std::chrono::steady_clock::now() < deadline);
        std::this_thread::sleep_for(2ms);
    }
}

void checkReaped() {
    CHECK(waitpid(-1, nullptr, WNOHANG) == -1 && errno == ECHILD);
}

void captureEof() {
    FakeFFmpeg tool;
    tool.install(R"(
        while [ "$1" != "-i" ]; do shift; done
        [ "$2" = 'Mic A & B' ]
        printf '\000'
        /bin/sleep 0.02
        printf '\200\000\100\000\300'
    )");
    std::vector<float> samples;
    std::vector<double> pts;
    FFmpegPulseCapture capture("Mic A & B", 16000, 2,
        [&](const std::vector<float>& pcm, double time) {
            samples.insert(samples.end(), pcm.begin(), pcm.end());
            pts.push_back(time);
        });
    for (int run = 0; run < 2; ++run) {
        samples.clear();
        pts.clear();
        CHECK(capture.start()); // Second call must join the previous worker.
        await([&] { return !capture.isRunning(); });
        CHECK(samples == std::vector<float>({-1.0f, 0.5f, -0.5f}));
        CHECK(pts == std::vector<double>({0.0, 0.125}));
        checkReaped();
    }
    // Deliberately leave the final EOF worker for the destructor.
}

void captureStop() {
    FakeFFmpeg tool;
    tool.install(R"(
        trap '' TERM
        printf '\000\000'
        exec /bin/sleep 6
    )");
    std::atomic<int> calls{0};
    FFmpegPulseCapture capture("mic", 16000, 1, [&](const auto&, double) { ++calls; });
    CHECK(capture.start());
    await([&] { return calls.load() == 1; });
    auto start = std::chrono::steady_clock::now();
    std::thread other([&] { capture.stop(); });
    capture.stop();
    other.join();
    capture.stop();
    CHECK(std::chrono::steady_clock::now() - start < 2s);
    CHECK(!capture.isRunning());
    checkReaped();
}

void captureErrors() {
    FakeFFmpeg tool;
    // An exec failure may be reported by spawn itself or by child exit.
    // In either case it must produce no PCM and leave no worker or child.
    std::atomic<int> invalidCalls{0};
    FFmpegPulseCapture capture("mic", 16000, 1, [&](const auto&, double) { ++invalidCalls; });
    if (capture.start()) {
        await([&] { return !capture.isRunning(); });
    }
    CHECK(!capture.isRunning());
    capture.stop();
    CHECK(invalidCalls == 0);
    checkReaped();
    tool.install("printf '\\000\\000\\000\\000'");
    CHECK(!FFmpegPulseCapture("mic", 0, 1, {}).start());
    CHECK(!FFmpegPulseCapture("mic", 16000, -1, {}).start());
    int calls = 0;
    FFmpegPulseCapture self("mic", 16000, 1, [&](const auto&, double) {
        ++calls;
        self.stop();
    });
    CHECK(self.start());
    await([&] { return !self.isRunning(); });
    self.stop();
    CHECK(calls == 1);
    checkReaped();
}
} // namespace

int main(int argc, char** argv) {
    try {
        CHECK(argc == 2);
        const std::string name = argv[1];
        if (name == "buffer_capacity") bufferCapacity();
        else if (name == "buffer_warning") bufferWarning();
        else if (name == "buffer_clear") bufferClear();
        else if (name == "capture_eof") captureEof();
        else if (name == "capture_stop") captureStop();
        else if (name == "capture_errors") captureErrors();
        else throw std::runtime_error("unknown test: " + name);
        std::cout << "PASS " << name << '\n';
    } catch (const std::exception& e) {
        std::cerr << "FAIL: " << e.what() << '\n';
        return 1;
    }
}
