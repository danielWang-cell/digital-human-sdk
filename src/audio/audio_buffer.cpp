#include <mutex>
#include <condition_variable>
#include <stdexcept>
#include <algorithm>
#include <utility>
#include <chrono>

#include "audio/audio_buffer.h"

namespace DigitalHuman {
namespace Audio {

struct AudioBuffer::Impl {
    std::vector<float> buffer; // 物理存储：一大块连续内存
    size_t capacity;           // 总容量
    
    // 逻辑状态：共享资源
    size_t read_pos = 0;       // 读指针
    size_t write_pos = 0;      // 写指针
    size_t current_size = 0;   // 当前有效数据量 

    // 线程同步工具
    mutable std::mutex mtx;               // 互斥锁：保护上述所有状态
    std::condition_variable not_empty_cv; // 信号量：通知有数据了
    std::condition_variable not_full_cv;  // 信号量：通知有空位了

    std::shared_ptr<const WarningCallback> warning_cb;

    Impl(size_t cap) : capacity(cap) {
        if (!capacity) throw std::invalid_argument("AudioBuffer capacity must be positive");
        buffer.resize(capacity, 0.0f);
    }

    // 写入逻辑 (必须在锁内调用)
    // 处理环形回绕的核心逻辑
    void write_internal(const float* data, size_t len) {
        // 分两步写入：
        // 1. 从 write_pos 到 数组末尾
        // 2. 如果没写完，从 数组开头 继续写
        size_t first_chunk = std::min(len, capacity - write_pos);
        std::copy(data, data + first_chunk, buffer.begin() + write_pos);
        
        size_t second_chunk = len - first_chunk;
        if (second_chunk > 0) {
            std::copy(data + first_chunk, data + len, buffer.begin());
        }

        // 更新写指针 (环形移动)
        write_pos = (write_pos + len) % capacity;
        current_size += len;
    }

    // 读取逻辑 (必须在锁内调用) 
    void read_internal(std::vector<float>& out, size_t len) {
        out.resize(len);
        
        // 分两步读取
        size_t first_chunk = std::min(len, capacity - read_pos);
        std::copy(buffer.begin() + read_pos, buffer.begin() + read_pos + first_chunk, out.begin());

        size_t second_chunk = len - first_chunk;
        if (second_chunk > 0) {
            std::copy(buffer.begin(), buffer.begin() + second_chunk, out.begin() + first_chunk);
        }

        // 更新读指针 (环形移动)
        read_pos = (read_pos + len) % capacity;
        current_size -= len;
    }

    size_t push(const std::vector<float>& data, BufferOverflowStrategy strategy) {
        if (data.empty()) return 0;
        const size_t length = std::min(data.size(), capacity);
        const size_t truncated = data.size() - length;
        size_t lost = 0;
        size_t written = length;

        std::unique_lock<std::mutex> lock(mtx);
        const size_t available = capacity - current_size;
        if (length > available) {
            if (strategy == BufferOverflowStrategy::Drop) {
                lost = length;
                written = 0;
            } else if (strategy == BufferOverflowStrategy::Overwrite) {
                lost = length - available;
                read_pos = (read_pos + lost) % capacity;
                current_size -= lost;
            } else {
                not_full_cv.wait(lock, [&] { return capacity - current_size >= length; });
            }
        }

        if (written) write_internal(data.data() + truncated, written);
        const auto cb = (truncated || lost) ? warning_cb : nullptr;
        const float fill = static_cast<float>(current_size) / static_cast<float>(capacity);
        lock.unlock();

        // 不同等待者可能请求不同长度。唤醒所有符合条件的消费者。
        if (written) not_empty_cv.notify_all();
        // 保留一次截断、一次溢出两种告警，允许回调重新查询缓冲区。
        if (cb && truncated) (*cb)(1.0f, truncated);
        if (cb && lost) (*cb)(fill, lost);
        return written;
    }

    bool pull(std::vector<float>& out_data, size_t min_samples, int timeout_ms) {
        if (min_samples > capacity) return false;
        std::unique_lock<std::mutex> lock(mtx);

        // 等待条件：当前有效数据量 >= 期望读取量
        bool success = false;
        
        if (timeout_ms < 0) {
            // 非阻塞模式：立即检查
            success = (current_size >= min_samples);
        } else if (timeout_ms == 0) {
            // 永久阻塞模式
            not_empty_cv.wait(lock, [&]{ return current_size >= min_samples; });
            success = true;
        } else {
            // 超时阻塞模式：等一段时间
            success = not_empty_cv.wait_for(lock, std::chrono::milliseconds(timeout_ms), 
                                          [&]{ return current_size >= min_samples; });
        }

        if (success) {
            // 执行读取
            read_internal(out_data, min_samples);
            
            // 唤醒正在等待空间的生产者 (如果是 Block 策略)
            lock.unlock();
            not_full_cv.notify_all();
            return true;
        } else {
            return false; // 超时或数据不足
        }
    }
};

// Pimpl 外部接口实现
AudioBuffer::AudioBuffer(size_t capacity_samples) : pImpl(std::make_unique<Impl>(capacity_samples)) {}
AudioBuffer::~AudioBuffer() = default;
AudioBuffer::AudioBuffer(AudioBuffer&&) noexcept = default;
AudioBuffer& AudioBuffer::operator=(AudioBuffer&&) noexcept = default;

size_t AudioBuffer::push(const std::vector<float>& data, BufferOverflowStrategy strategy) {
    return pImpl->push(data, strategy);
}

bool AudioBuffer::pull(std::vector<float>& out_data, size_t min_samples, int timeout_ms) {
    return pImpl->pull(out_data, min_samples, timeout_ms);
}

void AudioBuffer::setWarningCallback(WarningCallback cb) {
    auto next = cb ? std::make_shared<const WarningCallback>(std::move(cb)) : nullptr;
    std::lock_guard<std::mutex> lock(pImpl->mtx);
    pImpl->warning_cb.swap(next);
}

size_t AudioBuffer::size() const {
    std::lock_guard<std::mutex> lock(pImpl->mtx);
    return pImpl->current_size;
}

size_t AudioBuffer::capacity() const {
    return pImpl->capacity;
}

float AudioBuffer::occupancy() const {
    std::lock_guard<std::mutex> lock(pImpl->mtx);
    if (pImpl->capacity == 0) return 0.0f;
    return (float)pImpl->current_size / pImpl->capacity;
}

void AudioBuffer::clear() {
    {
        std::lock_guard<std::mutex> lock(pImpl->mtx);
        pImpl->read_pos = 0;
        pImpl->write_pos = 0;
        pImpl->current_size = 0;
    }
    pImpl->not_full_cv.notify_all();
}

} // namespace Audio
} // namespace DigitalHuman