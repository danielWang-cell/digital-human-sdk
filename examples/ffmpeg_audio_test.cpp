#include <cerrno>
#include <iostream>

extern "C" {
#include <libavcodec/avcodec.h>
#include <libavformat/avformat.h>
}

namespace {

// A decoder diagnostic: inspect the first ten frames before any resampling.
struct AudioProbe {
    AVFormatContext* format = nullptr;
    AVCodecContext* codec = nullptr;
    AVPacket* packet = nullptr;
    AVFrame* frame = nullptr;
    int frames = 0;
    static constexpr int limit = 10;

    AudioProbe() = default;
    AudioProbe(const AudioProbe&) = delete;
    AudioProbe& operator=(const AudioProbe&) = delete;

    ~AudioProbe() {
        av_frame_free(&frame);
        av_packet_free(&packet);
        avcodec_free_context(&codec);
        avformat_close_input(&format);
    }

    bool inspect(const AVPacket* input) {
        if (avcodec_send_packet(codec, input) < 0) return false;
        while (frames < limit) {
            const int rc = avcodec_receive_frame(codec, frame);
            if (rc == AVERROR(EAGAIN)) return input != nullptr;
            if (rc == AVERROR_EOF) return input == nullptr;
            if (rc < 0 || (frame->flags & AV_FRAME_FLAG_CORRUPT) || frame->decode_error_flags)
                return false;
            std::cout << "Frame " << ++frames << ": samples=" << frame->nb_samples
                      << ", pts=" << frame->pts << '\n';
        }
        return true;
    }

    bool run(const char* path) {
        if (avformat_open_input(&format, path, nullptr, nullptr) < 0 ||
            avformat_find_stream_info(format, nullptr) < 0) return false;
        const int index = av_find_best_stream(format, AVMEDIA_TYPE_AUDIO, -1, -1, nullptr, 0);
        if (index < 0) return false;
        auto* params = format->streams[index]->codecpar;
        auto* decoder = avcodec_find_decoder(params->codec_id);
        if (!decoder) return false;
        codec = avcodec_alloc_context3(decoder);
        if (!codec || avcodec_parameters_to_context(codec, params) < 0 ||
            avcodec_open2(codec, decoder, nullptr) < 0) return false;
#if LIBAVCODEC_VERSION_INT >= AV_VERSION_INT(59, 37, 100)
        const int channels = codec->ch_layout.nb_channels;
#else
        const int channels = codec->channels;
#endif
        std::cout << "Stream " << index << ", " << decoder->name << ", "
                  << codec->sample_rate << " Hz, channels=" << channels << '\n';
        packet = av_packet_alloc();
        frame = av_frame_alloc();
        if (!packet || !frame) return false;
        while (frames < limit) {
            const int rc = av_read_frame(format, packet);
            if (rc == AVERROR_EOF) return inspect(nullptr) && frames > 0;
            if (rc < 0) return false;
            if (packet->stream_index == index &&
                ((packet->flags & AV_PKT_FLAG_CORRUPT) || !inspect(packet))) return false;
            av_packet_unref(packet);
        }
        return true;
    }
};

} // namespace

int main(int argc, char** argv) {
    if (argc != 2) {
        std::cerr << "Usage: " << argv[0] << " <audio_file_path>\n";
        return 2;
    }
    if (!AudioProbe{}.run(argv[1])) {
        std::cerr << "Unable to decode an audio preview from " << argv[1] << '\n';
        return 1;
    }
    return 0;
}
