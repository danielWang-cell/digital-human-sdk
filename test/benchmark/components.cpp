#include "audio/audio_buffer.h"
#include "audio/audio_framer.h"
#include "audio/audio_preprocessor.h"
#include "utils/thread_safe_queue.h"

#ifdef DH_BENCH_MEL
#include "audio/audio_mel_feature_extract.h"
#endif

#include <algorithm>
#include <charconv>
#include <chrono>
#include <cmath>
#include <iomanip>
#include <iostream>
#include <numeric>
#include <stdexcept>
#include <string>
#include <vector>

using namespace DigitalHuman::Audio;
using Clock = std::chrono::steady_clock;

// Consume the result of each batch. The timed calls use the same input every run.
template<class F>
void measure(const char* name, int repetitions, int batch, F operation) {
    double checksum = 0;
    for (int i = 0; i < 5; ++i) checksum += operation();
    std::vector<double> us;
    us.reserve(repetitions);
    for (int i = 0; i < repetitions; ++i) {
        auto start = Clock::now();
        for (int j = 0; j < batch; ++j) checksum += operation();
        auto elapsed = Clock::now() - start;
        us.push_back(std::chrono::duration<double, std::micro>(elapsed).count() / batch);
    }
    std::sort(us.begin(), us.end());
    auto quantile = [&](double q) { return us[static_cast<size_t>(std::ceil(q * us.size())) - 1]; };
    std::cout << name << ',' << repetitions << ',' << batch << ','
              << std::accumulate(us.begin(), us.end(), 0.0) / repetitions << ','
              << quantile(0.50) << ',' << quantile(0.95) << ',' << checksum << '\n';
}

int main(int argc, char** argv) {
    int n = 100;
    if (argc == 2) {
        const std::string text(argv[1]);
        const auto end = text.data() + text.size();
        auto result = std::from_chars(text.data(), end, n);
        if (result.ec != std::errc{} || result.ptr != end) n = 0;
    }
    if (argc > 2 || n < 1 || n > 100000) {
        std::cerr << "Usage: component_benchmark [1..100000]\n";
        return 2;
    }

    std::vector<float> pcm(16000);
    for (size_t i = 0; i < pcm.size(); ++i) pcm[i] = (static_cast<int>(i % 257) - 128) / 128.0f;
    AudioFramer framer(16000, 25, 10, WindowType::Hamming);
    AudioPreprocessor pre;
    AudioBuffer buffer(2048);
    std::vector<float> chunk(pcm.begin(), pcm.begin() + 512), out, scratch;
    ThreadSafeQueue<std::vector<float>> queue(50);
    const std::vector<float> mel(1280, 0.25f);
    std::cout << std::fixed << std::setprecision(6)
              << "case,samples,batch,mean_us,p50_us,p95_us,checksum\n";
    measure("framer_16000", n, 1, [&] {
        auto frames = framer.process(pcm);
        if (frames.size() != 99 || frames.back().size() != 400) throw std::runtime_error("framer");
        return frames.front()[200] + frames.back()[200];
    });
    measure("preemphasis_copy_16000", n, 10, [&] {
        scratch = pcm;
        pre.preEmphasize(scratch);
        return scratch.back();
    });
#ifdef DH_BENCH_MEL
    MelFeatureExtractor extractor(16000, 800, 80);
    const std::vector<float> window(pcm.begin(), pcm.begin() + 800);
    measure("mel_extract_800", n, 1, [&] {
        const auto feature = extractor.extract(window);
        if (feature.type() != CV_32F || feature.total() != 80) throw std::runtime_error("mel");
        return feature.at<float>(0, 10);
    });
#endif
    measure("ring_roundtrip_512", n, 100, [&] {
        if (buffer.push(chunk) != 512 || !buffer.pull(out, 512, -1)) throw std::runtime_error("ring");
        return out.back();
    });
    measure("queue_copy_roundtrip_1280", n, 100, [&] {
        if (!queue.push(mel)) throw std::runtime_error("push");
        auto data = queue.pop(-1);
        if (!data || data->size() != 1280) throw std::runtime_error("pop");
        return data->back();
    });
}
