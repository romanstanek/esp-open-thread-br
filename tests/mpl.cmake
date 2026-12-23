include("${CMAKE_CURRENT_LIST_DIR}/ot_simulation.cmake")
cmake_language(DEFER CALL openbr_simulation openbr-mpl ot-test-ip6 mpl.cpp)
