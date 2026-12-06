#include "task_harness.h"
#include <json/json.h>
#include <string>

TASK_TEST(test_merge_non_object_this) {
  Json::Value v(42);
  Json::Value other(Json::objectValue);
  other["a"] = 10;
  v.merge(other);
  CHECK(v.isObject());
  CHECK_EQ(v["a"].asInt(), 10);
}

TASK_TEST(test_merge_non_object_other) {
  Json::Value v(Json::objectValue);
  v["a"] = 1;
  Json::Value other("hello");
  v.merge(other);
  CHECK(v.isString());
  CHECK_EQ(v.asString(), std::string("hello"));
}

TASK_TEST(test_merge_disjoint_objects) {
  Json::Value v(Json::objectValue);
  v["a"] = 1;
  Json::Value other(Json::objectValue);
  other["b"] = 2;
  v.merge(other);
  CHECK_EQ(v["a"].asInt(), 1);
  CHECK_EQ(v["b"].asInt(), 2);
  CHECK_EQ(v.size(), 2u);
}

TASK_TEST(test_merge_overwrite_primitives) {
  Json::Value v(Json::objectValue);
  v["a"] = 1;
  v["b"] = "old";
  v["c"] = Json::objectValue;
  v["c"]["x"] = 10;

  Json::Value other(Json::objectValue);
  other["a"] = 2;
  other["b"] = Json::objectValue;
  other["b"]["new_key"] = true;
  other["c"] = 999;

  v.merge(other);

  CHECK_EQ(v["a"].asInt(), 2);
  CHECK(v["b"].isObject());
  CHECK_EQ(v["b"]["new_key"].asBool(), true);
  CHECK_EQ(v["c"].asInt(), 999);
}

TASK_TEST(test_merge_recursive_objects) {
  Json::Value v(Json::objectValue);
  v["user"]["name"] = "Alice";
  v["user"]["settings"]["theme"] = "dark";
  v["user"]["settings"]["notifications"] = true;

  Json::Value other(Json::objectValue);
  other["user"]["age"] = 30;
  other["user"]["settings"]["theme"] = "light";
  other["user"]["settings"]["fontSize"] = 12;

  v.merge(other);

  CHECK_EQ(v["user"]["name"].asString(), std::string("Alice"));
  CHECK_EQ(v["user"]["age"].asInt(), 30);
  CHECK_EQ(v["user"]["settings"]["theme"].asString(), std::string("light"));
  CHECK_EQ(v["user"]["settings"]["notifications"].asBool(), true);
  CHECK_EQ(v["user"]["settings"]["fontSize"].asInt(), 12);
}

TASK_TEST(test_merge_array_overwrite) {
  Json::Value v(Json::objectValue);
  v["arr"] = Json::arrayValue;
  v["arr"].append(1);
  v["arr"].append(2);

  Json::Value other(Json::objectValue);
  other["arr"] = Json::arrayValue;
  other["arr"].append(3);

  v.merge(other);

  CHECK(v["arr"].isArray());
  CHECK_EQ(v["arr"].size(), 1u);
  CHECK_EQ(v["arr"][0].asInt(), 3);
}
