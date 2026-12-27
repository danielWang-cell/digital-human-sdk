#include "audio/audio_loader.h"

#include <cstdint>
#include <cstdlib>
#include <fstream>
#include <iostream>
#include <stdexcept>
#include <string>
#include <vector>
#include <unistd.h>

namespace {
using DigitalHuman::Audio::AudioLoader;

#define CHECK(expr) do { if (!(expr)) throw std::runtime_error(#expr); } while (false)

struct Fixture {
    char path[64] = "/tmp/dh-audio-XXXXXX.wav";
    Fixture() {
        int fd = mkstemps(path, 4);
        CHECK(fd >= 0);
        close(fd);
    }
    ~Fixture() { unlink(path); }

    void write(const std::string& bytes) {
        std::ofstream file(path, std::ios::binary);
        file.write(bytes.data(), static_cast<std::streamsize>(bytes.size()));
        file.close();
        CHECK(file.good());
    }
};

// Write explicitly little-endian fields, independent of host layout and padding.
void append(std::string& bytes, uint32_t value, unsigned count = 4) {
    for (unsigned i = 0; i < count; ++i) {
        bytes.push_back(static_cast<char>(value & 0xff));
        value >>= 8;
    }
}

std::string makeWav(uint32_t frames) {
    std::string body = "WAVEfmt ";
    append(body, 16);
    append(body, 1, 2);  // PCM
    append(body, 2, 2);
    append(body, 48000);
    append(body, 48000 * 4);
    append(body, 4, 2);
    append(body, 16, 2);
    body += "JUNK";
    append(body, 5);
    body += "extra";
    body.push_back('\0'); // RIFF chunks are word-aligned.
    body += "data";
    append(body, frames * 4);
    for (uint32_t i = 0; i < frames; ++i) {
        append(body, 12000, 2);
        append(body, static_cast<uint16_t>(-4000), 2);
    }
    std::string file = "RIFF";
    append(file, static_cast<uint32_t>(body.size()));
    return file + body;
}
} // namespace

int main() {
    try {
        Fixture input;
        AudioLoader loader;
        std::vector<int16_t> samples;
        auto reject = [&](const std::string& path) {
            samples = {42}; // No stale or partially decoded data after errors.
            CHECK(!loader.load(path, samples));
            CHECK(samples.empty());
        };
        reject(std::string(input.path) + ".missing");
        reject(input.path); // Empty file.
        input.write("not a media container");
        reject(input.path);
        input.write(makeWav(0));
        reject(input.path); // Valid header but no PCM frames.
        auto wav = makeWav(48000);
        input.write(wav.substr(0, wav.size() - 17)); // A truncated last packet.
        reject(input.path);

        input.write(wav);
        CHECK(!AudioLoader(0).load(input.path, samples));
        CHECK(loader.load(input.path, samples));
        CHECK(loader.getTargetSampleRate() == 16000);
        CHECK(samples.size() == 16000);
        // A correct downmix averages the two independent channels.
        for (auto sample : samples) CHECK(std::abs(static_cast<int>(sample) - 4000) <= 2);
        std::cout << "PASS 48000 stereo frames -> 16000 mono samples, errors rejected\n";
    } catch (const std::exception& e) {
        std::cerr << "FAIL: " << e.what() << '\n';
        return 1;
    }
}
