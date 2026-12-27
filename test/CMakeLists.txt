# These sources are also compiled by the full SDK. Keep this path free of media dependencies.
add_library(dh_components STATIC
    ../src/audio/audio_buffer.cpp
    ../src/audio/audio_framer.cpp
    ../src/audio/audio_preprocessor.cpp
    ../src/audio/ffmpeg_pulse_capture.cpp
    ../src/core/timestamp_manager.cpp)
target_include_directories(dh_components PUBLIC ${PROJECT_SOURCE_DIR}/include)
target_link_libraries(dh_components PUBLIC Threads::Threads)

if(BUILD_TESTING)
    function(dh_cases target source)
        add_executable(${target} ${source})
        target_link_libraries(${target} PRIVATE dh_components)
        foreach(case IN LISTS ARGN)
            add_test(NAME ${target}.${case} COMMAND ${target} ${case})
            set_tests_properties(${target}.${case} PROPERTIES TIMEOUT 10 LABELS "component")
        endforeach()
    endfunction()

    dh_cases(portable_tests unit/portable_tests.cpp
        queue_fifo queue_shutdown queue_waiters buffer_wrap framer preprocess vad sync metrics)
    dh_cases(runtime_tests unit/runtime_tests.cpp
        buffer_capacity buffer_warning buffer_clear capture_eof capture_stop capture_errors)

    if(DH_BUILD_SDK)
        add_executable(decoder_tests integration/decoder_tests.cpp)
        target_link_libraries(decoder_tests PRIVATE digital_human_core)
        add_test(NAME media.audio_decode COMMAND decoder_tests)
        set_tests_properties(media.audio_decode PROPERTIES TIMEOUT 15 LABELS "media")
        add_executable(pipeline_tests integration/pipeline_tests.cpp)
        target_link_libraries(pipeline_tests PRIVATE digital_human_core)
        add_test(NAME media.pipeline_fallback COMMAND pipeline_tests)
        set_tests_properties(media.pipeline_fallback PROPERTIES TIMEOUT 30 LABELS "media")
        add_executable(media_tests integration/media_tests.cpp)
        target_link_libraries(media_tests PRIVATE digital_human_core)
        foreach(case IN ITEMS audio_features audio_short model_lifetime tensor ncnn_contract render)
            add_test(NAME media.${case} COMMAND media_tests ${case})
            set_tests_properties(media.${case} PROPERTIES TIMEOUT 20 LABELS "media")
        endforeach()
    endif()

    if(NOT CMAKE_CROSSCOMPILING)
        find_package(Python3 QUIET COMPONENTS Interpreter)
        find_program(FFPROBE_BIN ffprobe)
        find_program(FFMPEG_BIN ffmpeg)
        if(Python3_Interpreter_FOUND AND FFPROBE_BIN AND FFMPEG_BIN)
            if(DH_BUILD_SDK)
                add_test(NAME media.cli_contract COMMAND ${Python3_EXECUTABLE}
                    ${CMAKE_CURRENT_SOURCE_DIR}/integration/cli_contract.py
                    $<TARGET_FILE:digital_human_app> $<TARGET_FILE:inference_benchmark>)
                set_tests_properties(media.cli_contract PROPERTIES TIMEOUT 30 LABELS "media")
            endif()
            add_test(NAME benchmark.contract
                COMMAND ${Python3_EXECUTABLE} ${CMAKE_CURRENT_SOURCE_DIR}/integration/verify_benchmark.py)
            set_tests_properties(benchmark.contract PROPERTIES TIMEOUT 30 LABELS "script")
        else()
            message(STATUS "Skipping benchmark.contract (requires Python 3, ffmpeg and ffprobe)")
        endif()
    endif()
endif()

if(DH_BUILD_BENCHMARKS)
    add_executable(component_benchmark benchmark/components.cpp)
    if(DH_BUILD_SDK)
        target_compile_definitions(component_benchmark PRIVATE DH_BENCH_MEL=1)
        target_link_libraries(component_benchmark PRIVATE digital_human_core)
    else()
        target_link_libraries(component_benchmark PRIVATE dh_components)
    endif()
endif()
