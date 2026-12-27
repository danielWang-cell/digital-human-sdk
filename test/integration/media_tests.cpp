#include "audio/audio_process.h"
#include "model/input_processor.h"
#include "model/model_loader.h"
#include "model/output_processor.h"
#include "model/model_inference.h"
#include "utils/thread_safe_queue.h"
#include "video/render_process.h"

#include <atomic>
#include <future>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <iostream>
#include <stdexcept>
#include <thread>
#include <unistd.h>

using namespace DigitalHuman;
using namespace std::chrono_literals;
#define CHECK(expr) do { if (!(expr)) throw std::runtime_error(#expr); } while (false)

namespace {
void audio(size_t samples) {
    std::vector<double> times;
    bool valid = true;
    Audio::AudioProcessor processor([&](double pts, std::vector<float> mel) {
        times.push_back(pts);
        valid &= mel.size() == 1280;
        for (float x : mel) valid &= std::isfinite(x) && x >= -4.0f && x <= 4.0f;
    });
    CHECK(processor.start());
    for (size_t offset = 0; offset < samples; offset += 512) {
        std::vector<float> block(std::min<size_t>(512, samples - offset));
        for (size_t j = 0; j < block.size(); ++j) block[j] = 0.2f * std::sin((offset + j) * 0.1);
        processor.pushRawAudio(block, offset / 16.0);
    }
    processor.markInputFinished();
    auto deadline = std::chrono::steady_clock::now() + 5s;
    while (!processor.isDrained() && std::chrono::steady_clock::now() < deadline)
        std::this_thread::sleep_for(2ms);
    CHECK(processor.isDrained());
    processor.stop();
    CHECK(valid && times.size() == (samples < 800 ? 0 : (samples + 639) / 640));
    for (size_t i = 0; i < times.size(); ++i) CHECK(times[i] == 40.0 * i);
}

void modelLifetime() {
    std::atomic<int> failures{0};
    {
        Model::ModelLoader original;
        original.loadAsync("", [&](ncnn::Net* net, float) { if (!net) ++failures; });
        Model::ModelLoader moved(std::move(original));
        Model::ModelLoader other;
        other.loadAsync("", {});
        other = std::move(moved);
    }
    CHECK(failures == 1);
    {
        std::promise<void> done;
        Model::ModelLoader loader;
        loader.loadAsync("", [&](ncnn::Net*, float) {
            if (!loader.load("")) ++failures;
            done.set_value();
        });
        done.get_future().get();
    }
    CHECK(failures == 2);
}

void tensor() {
    Model::InputProcessor p;
    CHECK(p.processImage(cv::Mat(96, 96, CV_8UC1), {}).empty());
    CHECK(p.processImage(cv::Mat(96, 96, CV_8UC4), {}).empty());
    auto image = p.processImage(cv::Mat(96, 96, CV_8UC3, cv::Scalar(255, 127, 0)), {});
    CHECK(p.validateTensor(image, 6, 96, 96));
    const float* blue = image.channel(0);
    const float* unmasked = image.channel(3);
    CHECK(blue[0] == 1 && blue[95 * 96] == 0 && unmasked[95 * 96] == 1);
    CHECK(p.processAudio(std::vector<float>(1279)).empty());
    std::vector<float> mel(1280);
    mel[17] = -0.75f;
    auto audio = p.processAudio(mel);
    CHECK(p.validateTensor(audio, 1, 80, 16));
    CHECK(audio.row(1)[1] == -0.75f);
}

// Synthetic graph, no learned weights. Validates ncnn binding and accounting only.
void ncnnContract() {
    ncnn::Net net;
    net.opt.use_packing_layout = false;
    const char* graph =
        "7767517\n3 3\n"
        "Input mel 0 1 in0\n"
        "Input face 0 1 in1\n"
        "Crop channels 1 1 in1 out0 0=0 1=0 2=0 3=96 4=96 5=3\n";
    CHECK(net.load_param_mem(graph) == 0);
    alignas(4) const unsigned char weights[4] = {};
    CHECK(net.load_model(weights) >= 0);
    Model::ModelInference engine;
    ncnn::Mat audio(16, 80, 1), face(96, 96, 6), result;
    audio.fill(0.0f);
    face.fill(0.25f);
    CHECK(engine.infer(audio, face, result) != 0);
    engine.bindModel(&net);
    CHECK(engine.infer({}, face, result) != 0);
    CHECK(engine.getLatencyStats().sample_count == 0);
    CHECK(engine.infer(audio, face, result) == 0);
    CHECK(result.w == 96 && result.h == 96 && result.c == 3);
    CHECK(result.channel(2)[0] == 0.25f);
    Model::OutputProcessor processor;
    const auto output = processor.process(result, {}, {});
    CHECK(!output.empty() && output.type() == CV_8UC3);
    CHECK(output.at<cv::Vec3b>(0, 0)[2] == 64 && processor.validateLastOutput().is_valid);
    CHECK(engine.getLatencyStats().sample_count == 1);
    engine.resetLatencyStats();
    CHECK(engine.getLatencyStats().sample_count == 0);
}

void render() {
    struct File {
        char path[64] = "/tmp/dh-render-XXXXXX.avi";
        ~File() { std::remove(path); }
    } file;
    const int fd = mkstemps(file.path, 4);
    CHECK(fd >= 0);
    close(fd);
    ThreadSafeQueue<Video::VideoFrame> frames(3);
    Video::RenderProcessor renderer(frames, {});
    CHECK(renderer.start(true, file.path));
    for (int i = 0; i < 6; ++i) {
        Video::VideoFrame frame;
        frame.image = cv::Mat(64, 96, CV_8UC3, cv::Scalar::all(30 * i));
        frame.pts = 40 * i;
        CHECK(frames.push(std::move(frame)));
    }
    renderer.stop(true);
    CHECK(frames.empty());
    cv::VideoCapture result(file.path);
    CHECK(result.isOpened() && std::abs(result.get(cv::CAP_PROP_FPS) - 25.0) < 0.01);
    cv::Mat image;
    int count = 0;
    while (result.read(image)) {
        CHECK(image.size() == cv::Size(96, 64));
        CHECK(std::abs(cv::mean(image)[0] - 30 * count) < 10);
        ++count;
    }
    CHECK(count == 6);
}
} // namespace

int main(int argc, char** argv) {
    try {
        CHECK(argc == 2);
        std::string name(argv[1]);
        if (name == "audio_features") { audio(800); audio(16000); audio(16001); audio(257920); }
        else if (name == "audio_short") { audio(0); audio(799); }
        else if (name == "model_lifetime") modelLifetime();
        else if (name == "tensor") tensor();
        else if (name == "ncnn_contract") ncnnContract();
        else if (name == "render") render();
        else return 2;
    } catch (const std::exception& e) {
        std::cerr << "FAIL " << e.what() << '\n';
        return 1;
    }
}
