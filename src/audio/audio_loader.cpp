#include "audio/audio_loader.h"

#include <algorithm>
#include <cerrno>
#include <exception>

extern "C" {
#include <libavcodec/avcodec.h>
#include <libavformat/avformat.h>
#include <libavutil/channel_layout.h>
#include <libswresample/swresample.h>
}

namespace DigitalHuman::Audio {
namespace {

// One call owns one set of FFmpeg resources, including partially opened inputs.
struct Decoder {
    AVFormatContext* format = nullptr;
    AVCodecContext* codec = nullptr;
    SwrContext* swr = nullptr;
    AVPacket* packet = nullptr;
    AVFrame* frame = nullptr;
    int channels = 0;
    int source_rate = 0;
    AVSampleFormat source_format = AV_SAMPLE_FMT_NONE;
    std::vector<const uint8_t*> planes;
    std::vector<int16_t> scratch;

    Decoder() = default;
    Decoder(const Decoder&) = delete;
    Decoder& operator=(const Decoder&) = delete;

    ~Decoder() {
        av_frame_free(&frame);
        av_packet_free(&packet);
        swr_free(&swr);
        avcodec_free_context(&codec);
        avformat_close_input(&format);
    }

    bool configure(int target_rate) {
        source_rate = codec->sample_rate;
        source_format = codec->sample_fmt;
        if (source_rate <= 0 || source_format == AV_SAMPLE_FMT_NONE) return false;
#if LIBAVCODEC_VERSION_INT >= AV_VERSION_INT(59, 37, 100)
        // FFmpeg 5.1+ uses AVChannelLayout. WAV often provides only a count.
        channels = codec->ch_layout.nb_channels;
        if (channels <= 0) return false;
        AVChannelLayout mono = AV_CHANNEL_LAYOUT_MONO;
        AVChannelLayout fallback{};
        auto* input = &codec->ch_layout;
        if (input->order == AV_CHANNEL_ORDER_UNSPEC) {
            av_channel_layout_default(&fallback, channels);
            input = &fallback;
        }
        const int rc = swr_alloc_set_opts2(&swr, &mono, AV_SAMPLE_FMT_S16, target_rate,
                                           input, codec->sample_fmt, codec->sample_rate, 0, nullptr);
        av_channel_layout_uninit(&fallback);
        if (rc < 0) return false;
#else
        // Ubuntu 22.04 / FFmpeg 4.4 and FFmpeg 5.0 expose channel masks.
        channels = codec->channels;
        if (channels <= 0) return false;
        const int64_t mask = codec->channel_layout
            ? static_cast<int64_t>(codec->channel_layout)
            : av_get_default_channel_layout(channels);
        if (!mask) return false;
        swr = swr_alloc_set_opts(nullptr, AV_CH_LAYOUT_MONO, AV_SAMPLE_FMT_S16, target_rate,
                                 mask, codec->sample_fmt, codec->sample_rate, 0, nullptr);
#endif
        if (!swr || swr_init(swr) < 0) return false;
        planes.resize(av_sample_fmt_is_planar(codec->sample_fmt) ? channels : 1);
        return true;
    }

    int convert(const uint8_t** data, int count, std::vector<int16_t>& pcm) {
        const int bound = swr_get_out_samples(swr, count);
        if (bound < 0) return bound;
        scratch.resize(std::max(bound, 256));
        auto* dest = reinterpret_cast<uint8_t*>(scratch.data());
        const int n = swr_convert(swr, &dest, static_cast<int>(scratch.size()), data, count);
        if (n > 0) pcm.insert(pcm.end(), scratch.begin(), scratch.begin() + n);
        return n;
    }

    bool decode(const AVPacket* input, std::vector<int16_t>& pcm) {
        if (avcodec_send_packet(codec, input) < 0) return false;
        for (;;) {
            const int rc = avcodec_receive_frame(codec, frame);
            if (rc == AVERROR(EAGAIN)) return input != nullptr;
            if (rc == AVERROR_EOF) return input == nullptr;
            if (rc < 0 || (frame->flags & AV_FRAME_FLAG_CORRUPT) || frame->decode_error_flags ||
                frame->nb_samples <= 0 || !frame->extended_data ||
                frame->sample_rate != source_rate || frame->format != source_format) {
                return false;
            }
#if LIBAVCODEC_VERSION_INT >= AV_VERSION_INT(59, 37, 100)
            if (frame->ch_layout.nb_channels != channels) return false;
#else
            if (frame->channels != channels) return false;
#endif
            // extended_data also covers planar streams with > AV_NUM_DATA_POINTERS channels.
            std::copy_n(frame->extended_data, planes.size(), planes.begin());
            if (convert(planes.data(), frame->nb_samples, pcm) < 0) return false;
        }
    }

    bool read(const std::string& filename, int target_rate, std::vector<int16_t>& pcm) {
        if (target_rate <= 0 || filename.empty() ||
            avformat_open_input(&format, filename.c_str(), nullptr, nullptr) < 0 ||
            avformat_find_stream_info(format, nullptr) < 0) return false;
        // Match the CLI muxer's "-map 1:a:0" even if a later track is marked default.
        unsigned index = 0;
        while (index < format->nb_streams &&
               format->streams[index]->codecpar->codec_type != AVMEDIA_TYPE_AUDIO) ++index;
        if (index == format->nb_streams) return false;
        auto* params = format->streams[index]->codecpar;
        auto* decoder = avcodec_find_decoder(params->codec_id);
        if (!decoder) return false;
        codec = avcodec_alloc_context3(decoder);
        if (!codec || avcodec_parameters_to_context(codec, params) < 0 ||
            avcodec_open2(codec, decoder, nullptr) < 0 || !configure(target_rate)) return false;
        packet = av_packet_alloc();
        frame = av_frame_alloc();
        if (!packet || !frame) return false;

        int rc;
        while ((rc = av_read_frame(format, packet)) >= 0) {
            if (packet->stream_index == static_cast<int>(index) &&
                ((packet->flags & AV_PKT_FLAG_CORRUPT) || !decode(packet, pcm))) return false;
            av_packet_unref(packet);
        }
        if (rc != AVERROR_EOF || (format->pb && format->pb->error < 0)) return false;
        // Drain the decoder before flushing delayed samples from the resampler.
        if (!decode(nullptr, pcm)) return false;
        do {
            rc = convert(nullptr, 0, pcm);
        } while (rc > 0);
        return rc == 0 && !pcm.empty();
    }
};

} // namespace

struct AudioLoader::Impl {
    int target_rate;
    explicit Impl(int rate) : target_rate(rate) {}
};

AudioLoader::AudioLoader(int target_sample_rate)
    : pimpl(std::make_unique<Impl>(target_sample_rate)) {}

AudioLoader::~AudioLoader() = default;

bool AudioLoader::load(const std::string& filename, std::vector<int16_t>& out_pcm) {
    out_pcm.clear();
    try {
        std::vector<int16_t> decoded;
        Decoder session;
        if (!session.read(filename, pimpl->target_rate, decoded)) return false;
        out_pcm.swap(decoded);
        return true;
    } catch (const std::exception&) {
        return false;
    }
}

int AudioLoader::getTargetSampleRate() const {
    return pimpl->target_rate;
}

} // namespace DigitalHuman::Audio
