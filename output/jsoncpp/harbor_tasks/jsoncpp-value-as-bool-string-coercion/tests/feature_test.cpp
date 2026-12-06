#include "task_harness.h"
#include <json/json.h>
#include <string>

TASK_TEST(string_true_coercion) {
  Json::Value v1("true");
  Json::Value v2("TRUE");
  Json::Value v3("1");
  Json::Value v4("yes");
  Json::Value v5("ON");

  CHECK_EQ(v1.asBool(), true);
  CHECK_EQ(v2.asBool(), true);
  CHECK_EQ(v3.asBool(), true);
  CHECK_EQ(v4.asBool(), true);
  CHECK_EQ(v5.asBool(), true);
}

TASK_TEST(string_false_coercion) {
  Json::Value v1("false");
  Json::Value v2("FALSE");
  Json::Value v3("0");
  Json::Value v4("no");
  Json::Value v5("OFF");

  CHECK_EQ(v1.asBool(), false);
  CHECK_EQ(v2.asBool(), false);
  CHECK_EQ(v3.asBool(), false);
  CHECK_EQ(v4.asBool(), false);
  CHECK_EQ(v5.asBool(), false);
}

TASK_TEST(string_empty_coercion) {
  Json::Value v("");
  CHECK_EQ(v.asBool(), false);
}

TASK_TEST(string_invalid_coercion_throws) {
  Json::Value v1("hello");
  Json::Value v2("2");
  Json::Value v3("maybe");

  CHECK_THROWS(v1.asBool());
  CHECK_THROWS(v2.asBool());
  CHECK_THROWS(v3.asBool());
}

TASK_TEST(other_types_as_bool_unaffected) {
  Json::Value b(true);
  Json::Value n(Json::nullValue);
  Json::Value i(42);
  Json::Value r(0.0);

  CHECK_EQ(b.asBool(), true);
  CHECK_EQ(n.asBool(), false);
  CHECK_EQ(i.asBool(), true);
  CHECK_EQ(r.asBool(), false);
}
