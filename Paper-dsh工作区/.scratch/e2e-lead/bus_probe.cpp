#include "real_bring_up/follower_bus.hpp"
#include <chrono>
#include <cstdio>
#include <thread>
int main(int argc, char** argv) {
  if (argc < 2) return 2;
  real_bring_up::FollowerBusOptions o; o.port = argv[1];
  real_bring_up::FollowerBus bus(o);
  std::string err;
  if (!bus.open(err)) { std::printf("open fail: %s\n", err.c_str()); return 1; }
  std::this_thread::sleep_for(std::chrono::milliseconds(120));
  std::vector<int> ids;
  if (!bus.discover(ids, err)) { std::printf("discover fail: %s\n", err.c_str()); return 1; }
  for (int i = 0; i < 12; ++i) {
    std::vector<std::vector<uint8_t>> out;
    auto t0 = std::chrono::steady_clock::now();
    bool ok = bus.sync_read({1,2,3,4,5,6}, 0x28, 27, out, err);
    auto t1 = std::chrono::steady_clock::now();
    double ms = std::chrono::duration<double, std::milli>(t1 - t0).count();
    std::printf("read %d ok=%d %.2f ms size=%zu err=%s\n", i, ok, ms, out.size(), err.c_str());
  }
  bus.close();
  return 0;
}
