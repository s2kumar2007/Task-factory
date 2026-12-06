// Minimal test harness for generated C++ feature tests (header-only, no dependencies).
// Each TASK_TEST runs in isolation; the result is printed as "TASK_RESULT PASSED|FAILED <name>",
// which tests/poly_reward.py turns into feature::<name> outcomes.
#pragma once
#include <exception>
#include <functional>
#include <iostream>
#include <sstream>
#include <string>
#include <vector>

namespace task_harness {
struct Failure : std::exception {
  std::string msg;
  explicit Failure(std::string m) : msg(std::move(m)) {}
  const char* what() const noexcept override { return msg.c_str(); }
};
struct Case {
  const char* name;
  std::function<void()> fn;
};
inline std::vector<Case>& registry() {
  static std::vector<Case> r;
  return r;
}
struct Registrar {
  Registrar(const char* name, std::function<void()> fn) { registry().push_back({name, std::move(fn)}); }
};
template <typename A, typename B>
inline std::string describe(const A& a, const B& b) {
  std::ostringstream os;
  os << "expected: " << b << ", actual: " << a;
  return os.str();
}
}  // namespace task_harness

#define TASK_CONCAT_(a, b) a##b
#define TASK_TEST(name)                                                                 \
  static void TASK_CONCAT_(task_test_, name)();                                         \
  static ::task_harness::Registrar TASK_CONCAT_(task_reg_, name)(#name, TASK_CONCAT_(task_test_, name)); \
  static void TASK_CONCAT_(task_test_, name)()

#define TASK_FAIL_AT_(msg)                                                              \
  do {                                                                                  \
    std::ostringstream task_os_;                                                        \
    task_os_ << __FILE__ << ":" << __LINE__ << ": " << msg;                             \
    throw ::task_harness::Failure(task_os_.str());                                      \
  } while (0)

#define CHECK(cond)                                                                     \
  do {                                                                                  \
    if (!(cond)) TASK_FAIL_AT_("CHECK(" #cond ") failed");                              \
  } while (0)

#define CHECK_EQ(actual, expected)                                                      \
  do {                                                                                  \
    const auto& task_a_ = (actual);                                                     \
    const auto& task_e_ = (expected);                                                   \
    if (!(task_a_ == task_e_))                                                          \
      TASK_FAIL_AT_("CHECK_EQ(" #actual ", " #expected ") " << ::task_harness::describe(task_a_, task_e_)); \
  } while (0)

#define CHECK_THROWS(stmt)                                                              \
  do {                                                                                  \
    bool task_threw_ = false;                                                           \
    try {                                                                               \
      stmt;                                                                             \
    } catch (...) {                                                                     \
      task_threw_ = true;                                                               \
    }                                                                                   \
    if (!task_threw_) TASK_FAIL_AT_("CHECK_THROWS(" #stmt ") did not throw");           \
  } while (0)

#define CHECK_NOTHROW(stmt)                                                             \
  do {                                                                                  \
    try {                                                                               \
      stmt;                                                                             \
    } catch (const std::exception& task_e_) {                                           \
      TASK_FAIL_AT_("CHECK_NOTHROW(" #stmt ") threw: " << task_e_.what());              \
    } catch (...) {                                                                     \
      TASK_FAIL_AT_("CHECK_NOTHROW(" #stmt ") threw a non-standard exception");         \
    }                                                                                   \
  } while (0)

int main() {
  int failed = 0;
  for (auto& c : ::task_harness::registry()) {
    try {
      c.fn();
      std::cout << "TASK_RESULT PASSED " << c.name << std::endl;
    } catch (const std::exception& e) {
      ++failed;
      std::cout << "TASK_RESULT FAILED " << c.name << std::endl << "  " << e.what() << std::endl;
    } catch (...) {
      ++failed;
      std::cout << "TASK_RESULT FAILED " << c.name << std::endl << "  unknown exception" << std::endl;
    }
  }
  return failed == 0 ? 0 : 1;
}
