# The pinned Nexus header specializes Get<Trel>() even when Node has no
# TREL member. Preinclude a corrected copy so the original include guard
# covers quoted includes in both the platform archive and its consumers.
set(path "${CMAKE_SOURCE_DIR}/tests/nexus/platform/nexus_node.hpp")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${path}")
file(READ "${path}" header)
set(line "template <> inline Nexus::Trel        &Instance::Get(void) { return static_cast<Nexus::Node *>(this)->mTrel; }")
string(REPLACE "${line}" "#if OPENTHREAD_CONFIG_RADIO_LINK_TREL_ENABLE\n#error Unexpected TREL in radio-only Nexus\n#endif" patched "${header}")
if(patched STREQUAL header OR patched MATCHES "Nexus::Trel")
    message(FATAL_ERROR "Review Nexus TREL specialization against the pinned SDK")
endif()
set(output "${CMAKE_BINARY_DIR}/radio_node.hpp")
file(CONFIGURE OUTPUT "${output}" CONTENT "@patched@" @ONLY)
target_compile_options(ot-nexus-platform PUBLIC "$<$<COMPILE_LANGUAGE:CXX>:-include${output}>")
