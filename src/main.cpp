#include <iostream>
#include <vector>
#include <string>
#include <thread>
#include <chrono>
#include <atomic>
#include <cerrno>
#include <filesystem>
#include <spawn.h>
#include <sys/wait.h>
#include <unistd.h>
#include <cstdlib>
#include <algorithm>
#include <cstdio>
#include <iomanip>

#include <opencv2/opencv.hpp>
#include "audio/audio_loader.h"

#include "core/pipeline.h"
#include "audio/audio_process.h"
#include "core/face_detector.h" // 引入人脸诊断

using namespace DigitalHuman::Core;
using namespace DigitalHuman::Audio;

// 计时器辅助类
struct Timer {
    std::string name;
    std::chrono::steady_clock::time_point start;

    Timer(std::string n) : name(n), start(std::chrono::steady_clock::now()) {
    }

    void stop() {
        auto end = std::chrono::steady_clock::now();
        auto diff = std::chrono::duration_cast<std::chrono::milliseconds>(end - start).count();
        std::cout << "[Timer] " << name << " 耗时: " << diff << " ms" << std::endl;
    }
};

namespace {
namespace fs = std::filesystem;

struct TemporaryVideo {
    fs::path dir;
    TemporaryVideo() {
        std::string pattern = (fs::temp_directory_path() / "digital-human-XXXXXX").string();
        if (mkdtemp(pattern.data())) dir = pattern;
    }
    ~TemporaryVideo() {
        std::error_code ignored;
        if (!dir.empty()) {
            fs::remove(dir / "silent.avi", ignored);
            fs::remove(dir, ignored);
        }
    }
};

bool merge(const std::string& silent, const std::string& audio, const std::string& output) {
    std::vector<std::string> args{
        "ffmpeg", "-nostdin", "-v", "error", "-y", "-i", silent,
        "-i", fs::absolute(audio).string(), "-map", "0:v:0", "-map", "1:a:0",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
        fs::absolute(output).string()
    };
    std::vector<char*> argv;
    for (auto& arg : args) argv.push_back(arg.data());
    argv.push_back(nullptr);
    pid_t pid;
    if (posix_spawnp(&pid, argv.front(), nullptr, nullptr, argv.data(), environ) != 0) return false;
    int status = 0;
    pid_t result;
    do { result = waitpid(pid, &status, 0); } while (result < 0 && errno == EINTR);
    return result == pid && WIFEXITED(status) && WEXITSTATUS(status) == 0 &&
           fs::is_regular_file(output) && fs::file_size(output) > 0;
}
} // namespace

int main(int argc, char** argv) {
    std::cout << "========== Digital Human 诊断与推理引擎 ==========\n" << std::endl;

    if (argc < 4) {
        std::cout << "用法: ./bin/digital_human_app <图片> <音频> <输出.mp4> [模型目录]\n";
        return -1;
    }

    const std::string face_path    = argv[1];
    const std::string audio_input  = argv[2];
    const std::string video_output = argv[3];
    // 因为在 build 下运行，默认上一级目录寻找 models
    const std::string model_dir    = (argc >= 5) ? argv[4] : "../models"; 

    std::vector<int16_t> pcm;
    Timer decode_timer("音频解析");
    if (!AudioLoader(16000).load(audio_input, pcm) || pcm.size() < 800) {
        std::cerr << "需要至少 50 ms 的可解码音频" << std::endl;
        return 2;
    }
    decode_timer.stop();

    // 1. 加载图片并进行人脸诊断
    cv::Mat base_face = cv::imread(face_path);

    if (base_face.empty()) {
        std::cerr << "致命错误: 无法加载底图 " << face_path << std::endl;
        return -1;
    }

    std::cout << "[Step 1] 正在进行人脸特征点诊断..." << std::endl;
    {
        FaceDetector detector;
        std::string landmark_model = model_dir + "/shape_predictor_68_face_landmarks.dat";

        if (!detector.loadLandmarkModel(landmark_model)) {
            std::cerr << "无法加载关键点模型: " << landmark_model << std::endl;
            return 2;
        } else {
            auto rects = detector.detect(base_face);

            if (rects.empty()) {
                std::cerr << "致命错误: 未在图中检测到人脸！请检查图片内容。" << std::endl;
                return -1;
            }

            if (const char* debug = std::getenv("DH_DEBUG_IMAGES"); debug && std::string(debug) == "1") {
                cv::Mat diagnostic = base_face.clone();
                cv::rectangle(diagnostic, rects[0], cv::Scalar(0, 255, 0), 2);
                auto landmarks = detector.getLandmarks(base_face, rects[0]);
                for (size_t i = 0; i < landmarks.size(); ++i) {
                    auto color = i >= 48 ? cv::Scalar(0, 0, 255) : cv::Scalar(0, 255, 0);
                    cv::circle(diagnostic, landmarks[i], 2, color, -1);
                }
                cv::imwrite("debug_face_detection.jpg", diagnostic);
            }
        }
    }

    // 2. 启动流水线
    Timer pipeline_timer("全链路推理与渲染");
    Pipeline pipeline;

    if (const char* cache_env = std::getenv("DH_STATIC_FACE_CACHE")) {
        pipeline.setStaticFaceCacheEnabled(std::string(cache_env) != "0");
    }
    
    TemporaryVideo temp;
    if (temp.dir.empty()) return 2;
    const auto temp_silent_video = (temp.dir / "silent.avi").string();

    if (!pipeline.start(model_dir, true, temp_silent_video)) {
        std::cerr << "无法启动 Pipeline" << std::endl;
        return -1;
    }

    // 3. 配置音频处理
    std::atomic<size_t> submitted{0};
    AudioProcessor audio_processor([&](double pts_ms, std::vector<float> mel_features) {
        InferenceTask task;
        task.pts_ms = pts_ms;
        task.audio_feature = std::move(mel_features);
        task.base_face = base_face;   // 静态图片采用浅拷贝就行
        if (pipeline.pushTask(task)) ++submitted;
    }, 16000);

    audio_processor.start();

    // 4. Feed decoded mono PCM in 32 ms blocks. PTS is derived from the sample index.
    constexpr size_t chunk_size = 512;
    std::vector<float> chunk;
    for (size_t i = 0; i < pcm.size(); i += chunk_size) {
        chunk.resize(std::min(chunk_size, pcm.size() - i));
        for (size_t j = 0; j < chunk.size(); ++j) chunk[j] = pcm[i + j] / 32768.0f;
        audio_processor.pushRawAudio(chunk, static_cast<double>(i) / 16.0);
    }
    audio_processor.markInputFinished();

    // 5. 循环监控进度
    std::cout << "\n[System] 正在执行 AI 推理..." << std::endl;

    while (pipeline.isHealthy()) {
        // Once drained is observed, no more audio callbacks can enqueue tasks.
        const bool drained = audio_processor.isDrained();
        const size_t t_size = pipeline.getTaskQueueSize();
        const size_t r_size = pipeline.getRenderQueueSize();

        std::cout << "\r[Progress] 推理中: " << std::setw(3) << t_size 
                  << " | 渲染中: " << std::setw(3) << r_size 
                  << " | 音频完毕: " << (drained ? "是" : "否") << "    " << std::flush;

        if (t_size == 0 && r_size == 0 && drained) {
            break; // stop() joins in-flight inference before draining the renderer.
        }

        std::this_thread::sleep_for(std::chrono::milliseconds(200));
    }
    audio_processor.stop();
    pipeline.stop();
    pipeline_timer.stop();
    const size_t inferred = pipeline.successfulFrames();
    const size_t expected = (pcm.size() + 639) / 640; // ceil(samples / (16 kHz / 25 fps))
    std::cout << "\n[Pipeline] submitted=" << submitted.load() << " inferred=" << inferred << std::endl;
    if (inferred != expected || submitted.load() != expected || !fs::is_regular_file(temp_silent_video)) {
        std::cerr << "离线帧数或临时视频异常，预期 " << expected << " 帧" << std::endl;
        return 3;
    }

    Timer merge_timer("FFmpeg 音视频合并");
    const bool merged = merge(temp_silent_video, audio_input, video_output);
    merge_timer.stop();
    if (!merged) {
        std::cerr << "[ERROR] 合并失败，请检查输出路径、FFmpeg 与编码器" << std::endl;
        return 4;
    }
    std::cout << "[DONE] " << video_output << std::endl;
    return 0;
}
