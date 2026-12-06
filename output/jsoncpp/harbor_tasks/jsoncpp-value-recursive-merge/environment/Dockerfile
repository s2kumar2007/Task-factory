# open-source-parsers/jsoncpp at commit 8519b8381f3c741ad1421f88237b1deda0b11412 (unmodified): CMake build, tests with ctest.
FROM gcc:13-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends cmake python3 git ca-certificates \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
RUN git init -q . \
 && git remote add origin https://github.com/open-source-parsers/jsoncpp.git \
 && git fetch -q --depth 1 origin 8519b8381f3c741ad1421f88237b1deda0b11412 \
 && git checkout -q FETCH_HEAD \
 && test "$(git rev-parse HEAD)" = "8519b8381f3c741ad1421f88237b1deda0b11412"
RUN cmake -S . -B build -DCMAKE_BUILD_TYPE=Release -DJSONCPP_WITH_POST_BUILD_UNITTEST=OFF \
      -DBUILD_STATIC_LIBS=ON -DBUILD_SHARED_LIBS=OFF -DBUILD_OBJECT_LIBS=OFF \
 && cmake --build build -j4
