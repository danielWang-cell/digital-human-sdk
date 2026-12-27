# Digital Human SDK CPU development image. The repository is mounted at run time.
FROM ubuntu:22.04
ARG DEBIAN_FRONTEND=noninteractive
ARG NCNN_BUILD_TOOLS=OFF
ARG INSTALL_PYTHON_TOOLS=OFF

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential cmake gdb git wget curl vim nano zip unzip tar pkg-config ninja-build \
    rsync locales ca-certificates procps python3 \
    libopencv-dev ffmpeg libavcodec-dev libavformat-dev libavutil-dev libswresample-dev libswscale-dev \
    portaudio19-dev libdlib-dev libopenblas-dev liblapack-dev libsqlite3-dev \
    && if [ "$NCNN_BUILD_TOOLS" = ON ]; then apt-get install -y --no-install-recommends libprotobuf-dev protobuf-compiler; fi \
    && if [ "$INSTALL_PYTHON_TOOLS" = ON ]; then apt-get install -y --no-install-recommends python3-pip; fi \
    && pkg-config --exists portaudio-2.0 \
    && rm -rf /var/lib/apt/lists/*

# ncnn 20250916. This tag includes an upstream CMake target for onnx2ncnn.
WORKDIR /opt
ARG BUILD_JOBS=2
RUN git clone --depth 1 --branch 20250916 https://github.com/Tencent/ncnn.git && \
    test "$(git -C ncnn rev-parse HEAD)" = c4193aadbbb56582aa87b1850dd3d98fb8fd936d && \
    cmake -S ncnn -B ncnn/build -DCMAKE_BUILD_TYPE=Release \
          -DNCNN_VERSION=20250916 -DNCNN_VULKAN=OFF -DNCNN_RUNTIME_CPU=ON \
          -DNCNN_BUILD_TOOLS="${NCNN_BUILD_TOOLS}" \
          -DNCNN_BUILD_BENCHMARK=OFF -DNCNN_BUILD_EXAMPLES=OFF \
          -DCMAKE_INSTALL_PREFIX=/usr/local && \
    cmake --build ncnn/build --parallel "$BUILD_JOBS" && \
    cmake --install ncnn/build && \
    test -f /usr/local/include/ncnn/net.h && \
    if [ "$NCNN_BUILD_TOOLS" = ON ]; then test -x /usr/local/bin/onnx2ncnn; fi && \
    rm -rf ncnn

# Optional export environment. Python packages are not pinned by the SDK.
RUN if [ "$INSTALL_PYTHON_TOOLS" = ON ]; then \
      pip3 install --no-cache-dir torch torchvision torchaudio --index-url https://download.pytorch.org/whl/cpu && \
      pip3 install --no-cache-dir diffusers transformers accelerate opencv-python onnx onnxsim huggingface_hub omegaconf soundfile einops; \
    fi

RUN locale-gen en_US.UTF-8 && useradd --create-home --shell /bin/bash sdk && \
    install -d -o sdk -g sdk /workspace
ENV LANG=en_US.UTF-8
ENV LANGUAGE=en_US:en
ENV LC_ALL=en_US.UTF-8

WORKDIR /workspace
USER sdk
CMD ["/bin/bash"]
