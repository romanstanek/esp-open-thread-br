include("${CMAKE_CURRENT_LIST_DIR}/ot_simulation.cmake")
cmake_language(DEFER CALL openbr_simulation openbr-lifecycle ot-test-srp_adv_proxy srp_lifecycle.cpp)
cmake_language(DEFER CALL openbr_simulation openbr-reverse-discovery ot-test-dnssd_discovery_proxy reverse_discovery.cpp)
