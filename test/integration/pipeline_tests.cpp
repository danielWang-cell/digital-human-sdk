#include "core/pipeline.h"

#include <dlib/image_processing/shape_predictor.h>
#include <opencv2/videoio.hpp>
#include <chrono>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <stdexcept>
#include <thread>

namespace fs = std::filesystem;
using namespace DigitalHuman::Core;
using namespace std::chrono_literals;

#define CHECK(expr) do { if (!(expr)) throw std::runtime_error(#expr); } while (false)

struct Fixtures {
    char path[64] = "/tmp/dh-pipeline-XXXXXX";
    Fixtures() { CHECK(mkdtemp(path)); }
    ~Fixtures() {
        std::error_code ignored;
        fs::remove_all(path, ignored);
    }
};

// A blank strip has no face. Exercise actual pipeline startup, detection,
// passthrough, draining and AVI decoding without impersonating Wav2Lip.
int main() {
    try {
        Fixtures files;
        const fs::path dir(files.path);
        const auto video = (dir / "silent.avi").string();
        Pipeline pipeline;
        CHECK(!pipeline.start(dir.string(), true, video));
        CHECK(!pipeline.isHealthy() && !pipeline.pushTask({}));

        // Valid, untrained fixtures for the failure path only.
        std::ofstream(dir / "wav2lip.ncnn.param")
            << "7767517\n3 3\nInput audio 0 1 in0\nInput face 0 1 in1\n"
               "Crop channels 1 1 in1 out0 0=0 1=0 2=0 3=96 4=96 5=3\n";
        std::ofstream(dir / "wav2lip.ncnn.bin", std::ios::binary).put(0);
        dlib::serialize((dir / "shape_predictor_68_face_landmarks.dat").string())
            << dlib::shape_predictor();
        CHECK(pipeline.start(dir.string(), true, video));
        CHECK(pipeline.isHealthy());
        InferenceTask task;
        task.audio_feature.resize(1280);
        task.base_face = cv::Mat::zeros(64, 1200, CV_8UC3);
        CHECK(pipeline.pushTask(task));
        const auto deadline = std::chrono::steady_clock::now() + 5s;
        while (pipeline.getTaskQueueSize() && std::chrono::steady_clock::now() < deadline)
            std::this_thread::sleep_for(1ms);
        CHECK(pipeline.getTaskQueueSize() == 0);
        pipeline.stop();
        CHECK(!pipeline.isHealthy() && pipeline.successfulFrames() == 0);
        cv::VideoCapture clip(video);
        cv::Mat img;
        CHECK(clip.read(img) && img.size() == task.base_face.size());
        CHECK(cv::mean(img)[0] < 5 && !clip.read(img));
    } catch (const std::exception& e) {
        std::cerr << "FAIL " << e.what() << '\n';
        return 1;
    }
}
