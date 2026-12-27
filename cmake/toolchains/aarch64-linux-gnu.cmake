# Linux AArch64, GNU ABI. See docs/ARM.md for the two build profiles.
set(CMAKE_SYSTEM_NAME Linux)
set(CMAKE_SYSTEM_PROCESSOR aarch64)
if(NOT CMAKE_CXX_COMPILER)
    set(CMAKE_CXX_COMPILER aarch64-linux-gnu-g++)
endif()

# Propagate the profile to compiler checks in nested try_compile projects.
list(APPEND CMAKE_TRY_COMPILE_PLATFORM_VARIABLES DH_BUILD_SDK)
list(REMOVE_DUPLICATES CMAKE_TRY_COMPILE_PLATFORM_VARIABLES)

# Build tools run on the host. Libraries, headers and packages must be for ARM.
set(CMAKE_FIND_ROOT_PATH_MODE_PROGRAM NEVER)
set(CMAKE_FIND_ROOT_PATH_MODE_LIBRARY ONLY)
set(CMAKE_FIND_ROOT_PATH_MODE_INCLUDE ONLY)
set(CMAKE_FIND_ROOT_PATH_MODE_PACKAGE ONLY)

if(CMAKE_SYSROOT)
    if(NOT IS_ABSOLUTE "${CMAKE_SYSROOT}" OR NOT IS_DIRECTORY "${CMAKE_SYSROOT}/usr/include")
        message(FATAL_ERROR "CMAKE_SYSROOT must be an absolute target root with usr/include")
    endif()
    get_filename_component(_dh_root "${CMAKE_SYSROOT}" REALPATH)
    if(_dh_root STREQUAL "/")
        message(FATAL_ERROR "Refusing to use the host / as an AArch64 sysroot")
    endif()
    set(CMAKE_FIND_ROOT_PATH "${_dh_root}")

    # The host's pkg-config reads only .pc files inside the target sysroot.
    unset(ENV{PKG_CONFIG_PATH})
    set(PKG_CONFIG_USE_CMAKE_PREFIX_PATH FALSE)
    set(ENV{PKG_CONFIG_SYSROOT_DIR} "${_dh_root}")
    set(_dh_pc_dirs)
    foreach(_dh_prefix IN ITEMS usr/local usr)
        foreach(_dh_lib IN ITEMS lib/aarch64-linux-gnu lib share)
            list(APPEND _dh_pc_dirs "${_dh_root}/${_dh_prefix}/${_dh_lib}/pkgconfig")
        endforeach()
    endforeach()
    list(JOIN _dh_pc_dirs ":" _dh_pc_path)
    set(ENV{PKG_CONFIG_LIBDIR} "${_dh_pc_path}")
elseif(NOT DEFINED DH_BUILD_SDK OR DH_BUILD_SDK)
    message(FATAL_ERROR "For the full SDK pass -DCMAKE_SYSROOT=/absolute/arm64-root, or select -DDH_BUILD_SDK=OFF for standalone tests")
else()
    # The portable tests use only the cross compiler's standard runtime.
    set(CMAKE_FIND_ROOT_PATH "/usr/aarch64-linux-gnu")
endif()
