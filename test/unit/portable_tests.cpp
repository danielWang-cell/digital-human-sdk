#include "audio/audio_buffer.h"
#include "audio/audio_framer.h"
#include "audio/audio_preprocessor.h"
#include "core/performance_metrics.h"
#include "core/timestamp_manager.h"
#include "utils/thread_safe_queue.h"

#include <cmath>
#include <future>
#include <iostream>
#include <stdexcept>
#include <string>
#include <type_traits>
#include <vector>

using namespace DigitalHuman::Audio;
using namespace DigitalHuman::Core;
using namespace std::chrono_literals;

#define CHECK(expr) do { if (!(expr)) throw std::runtime_error(#expr); } while (false)

namespace {
void queueFifo() {
    ThreadSafeQueue<std::unique_ptr<int>> q(2);
    CHECK(!q.pop(-1));
    CHECK(!q.pop(1));
    CHECK(q.push(std::make_unique<int>(8)));
    CHECK(q.push(std::make_unique<int>(9)));
    CHECK(q.size() == 2);
    auto first = q.pop(-1);
    CHECK(first && **first == 8);
    q.clear();
    CHECK(q.empty());
}

void queueShutdown() {
    ThreadSafeQueue<int> q(2);
    CHECK(q.push(13));
    q.shutdown();
    CHECK(q.isShutdown() && !q.push(14));
    CHECK(q.pop(0) == 13);
    CHECK(!q.pop(0));
    q.reset();
    CHECK(!q.isShutdown() && q.push(15) && q.pop(0) == 15);
}

void queueWaiters() {
    ThreadSafeQueue<int> full(1), empty(1);
    CHECK(full.push(1));
    std::promise<void> startedPush, startedPop;
    auto producer = std::async(std::launch::async, [&] {
        startedPush.set_value();
        return full.push(2);
    });
    auto consumer = std::async(std::launch::async, [&] {
        startedPop.set_value();
        return empty.pop(0);
    });
    startedPush.get_future().wait();
    startedPop.get_future().wait();
    auto pushed = producer.wait_for(25ms);
    auto popped = consumer.wait_for(25ms);
    full.shutdown();
    empty.shutdown();
    CHECK(pushed == std::future_status::timeout && popped == std::future_status::timeout);
    CHECK(!producer.get() && !consumer.get());
    CHECK(full.pop(0) == 1);
}

void bufferWrap() {
    AudioBuffer b(4);
    std::vector<float> out;
    CHECK(b.push({1, 2, 3}) == 3);
    CHECK(b.pull(out, 2, -1) && out == std::vector<float>({1, 2}));
    CHECK(b.push({4, 5, 6}) == 3 && b.occupancy() == 1);
    CHECK(b.push({7}, BufferOverflowStrategy::Drop) == 0);
    CHECK(b.push({7, 8}, BufferOverflowStrategy::Overwrite) == 2);
    CHECK(b.pull(out, 4, -1) && out == std::vector<float>({5, 6, 7, 8}));
    CHECK(!b.pull(out, 1, 1) && b.size() == 0);
    CHECK(b.push({1, 2, 3, 4, 5}, BufferOverflowStrategy::Overwrite) == 4);
    CHECK(b.pull(out, 4, 0) && out == std::vector<float>({2, 3, 4, 5}));
}

void frame() {
    static_assert(!std::is_copy_constructible_v<AudioFramer>);
    AudioFramer f(1000, 4, 2, WindowType::None);
    CHECK(f.getFrameSize() == 4 && f.getStrideSize() == 2);
    CHECK(f.process({}).empty());
    auto a = f.process({1, 2, 3, 4, 5});
    CHECK(a.size() == 2 && a[0] == std::vector<float>({1, 2, 3, 4}));
    CHECK(a[1] == std::vector<float>({3, 4, 5, 0}));
    auto h = AudioFramer(1000, 5, 2, WindowType::Hanning).process({1, 1, 1});
    CHECK(h.size() == 1 && h[0].size() == 5);
    CHECK(std::abs(h[0][2] - 1) < 1e-5 && h[0][0] == 0 && h[0][4] == 0);
}

void preprocess() {
    AudioPreprocessor p;
    std::vector<float> x{1, 2, 4};
    p.preEmphasize(x, 0.5f);
    CHECK(x == std::vector<float>({1, 1.5f, 3}));
    x = {0.0001f, -0.8f, 0.4f};
    p.denoise(x, -60);
    p.normalize(x, 0.5f);
    CHECK(x[0] == 0 && std::abs(x[1] + 0.5f) < 1e-5 && std::abs(x[2] - 0.25f) < 1e-5);
}

void vad() {
    AudioPreprocessor p;
    std::vector<float> x(320, 0);
    CHECK(p.detectSpeech(x).empty() && p.detectSpeech(x, 0).empty());
    x.insert(x.end(), 320, 0.8f);
    auto segments = p.detectSpeech(x);
    CHECK(segments.size() == 1 && segments[0].start_idx == 320 && segments[0].end_idx == 640);
}

void sync() {
    TimestampManager t;
    CHECK(t.getNextVideoPTS(0) == 0 && t.getNextVideoPTS(25) == 0);
    CHECK(t.getNextVideoPTS(25) == 40);
    t.updateAudioTime(16000, 16000);
    CHECK(t.checkSync(960) == SyncAction::Render && t.getDiff() == -40);
    CHECK(t.checkSync(1040) == SyncAction::Render);
    CHECK(t.checkSync(1041) == SyncAction::Wait);
    CHECK(t.checkSync(959) == SyncAction::Drop);
    CHECK(t.checkSync(500) == SyncAction::Drop);
    CHECK(t.checkSync(499) == SyncAction::Reset);
    t.reset();
    CHECK(t.getDiff() == 0 && t.getNextVideoPTS(25) == 0);
}

void metrics() {
    PerformanceMetrics m;
    m.add("decode", 2);
    m.add("decode", 4);
    { PerformanceMetrics::Scope scope(m, "frame"); }
    const auto& d = m.stages().at("decode");
    CHECK(d.samples == 2 && d.averageMs() == 3 && d.max_ms == 4);
    CHECK(m.stages().at("frame").samples == 1);
    m.reset();
    CHECK(m.stages().empty());
}
} // namespace

int main(int argc, char** argv) {
    if (argc != 2) return 2;
    const std::string test(argv[1]);
    try {
        if (test == "queue_fifo") queueFifo();
        else if (test == "queue_shutdown") queueShutdown();
        else if (test == "queue_waiters") queueWaiters();
        else if (test == "buffer_wrap") bufferWrap();
        else if (test == "framer") frame();
        else if (test == "preprocess") preprocess();
        else if (test == "vad") vad();
        else if (test == "sync") sync();
        else if (test == "metrics") metrics();
        else return 2;
    } catch (const std::exception& e) {
        std::cerr << test << " failed at " << e.what() << '\n';
        return 1;
    }
}
