#include "task_harness.h"
#include <json/json.h>
#include <string>

TASK_TEST(test_diff_equal_primitives) {
  Json::Value a(123);
  Json::Value b(123);
  Json::Value d = a.diff(b);
  CHECK(d.isNull());
}

TASK_TEST(test_diff_different_primitives) {
  Json::Value a(123);
  Json::Value b(456);
  Json::Value d = a.diff(b);
  CHECK_EQ(d.asInt(), 456);
}

TASK_TEST(test_diff_equal_objects) {
  Json::Value a;
  a["x"] = 1;
  Json::Value b;
  b["x"] = 1;
  Json::Value d = a.diff(b);
  CHECK(d.isNull());
}

TASK_TEST(test_diff_object_changes) {
  Json::Value a;
  a["common"] = 1;
  a["removed"] = 2;
  a["nested"] = Json::objectValue;
  a["nested"]["a"] = 10;

  Json::Value b;
  b["common"] = 1;
  b["added"] = 3;
  b["nested"] = Json::objectValue;
  b["nested"]["a"] = 20;
  b["nested"]["b"] = 30;

  Json::Value d = a.diff(b);
  CHECK(d.isObject());
  CHECK(!d.isMember("common"));
  CHECK(d.isMember("removed"));
  CHECK(d["removed"].isNull());
  CHECK(d.isMember("added"));
  CHECK_EQ(d["added"].asInt(), 3);
  CHECK(d.isMember("nested"));
  CHECK(d["nested"].isObject());
  CHECK_EQ(d["nested"]["a"].asInt(), 20);
  CHECK_EQ(d["nested"]["b"].asInt(), 30);
}

TASK_TEST(test_diff_non_object_types) {
  Json::Value a(Json::arrayValue);
  a.append(1);
  Json::Value b(Json::arrayValue);
  b.append(2);
  Json::Value d = a.diff(b);
  CHECK(d.isArray());
  CHECK_EQ(d[0].asInt(), 2);
}
