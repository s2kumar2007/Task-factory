#include "task_harness.h"
#include <json/json.h>
#include <string>

TASK_TEST(take_existing_key) {
  Json::Value val(Json::objectValue);
  val["a"] = 1;
  val["b"] = "test";

  Json::Value taken = val.take("a");
  CHECK_EQ(taken.asInt(), 1);
  CHECK_EQ(val.size(), 1);
  CHECK_EQ(val.isMember("a"), false);
  CHECK_EQ(val.isMember("b"), true);
  CHECK_EQ(val["b"].asString(), std::string("test"));
}

TASK_TEST(take_missing_key) {
  Json::Value val(Json::objectValue);
  val["b"] = 2;

  Json::Value taken = val.take("a", 42);
  CHECK_EQ(taken.asInt(), 42);
  CHECK_EQ(val.size(), 1);
  CHECK_EQ(val.isMember("b"), true);
}

TASK_TEST(take_from_non_object) {
  Json::Value val(123);
  Json::Value taken = val.take("a", "default");
  CHECK_EQ(taken.asString(), std::string("default"));
  CHECK_EQ(val.asInt(), 123);

  Json::Value arr(Json::arrayValue);
  arr.append(1);
  Json::Value taken_arr = arr.take("0", "default");
  CHECK_EQ(taken_arr.asString(), std::string("default"));
  CHECK_EQ(arr.size(), 1);
}

TASK_TEST(take_default_value_null) {
  Json::Value val(Json::objectValue);
  val["a"] = 1;

  Json::Value taken = val.take("b"); // default is nullValue
  CHECK_EQ(taken.isNull(), true);
}

TASK_TEST(take_complex_value) {
  Json::Value val(Json::objectValue);
  Json::Value sub(Json::objectValue);
  sub["x"] = "y";
  val["sub"] = sub;

  Json::Value taken = val.take("sub");
  CHECK_EQ(taken.isObject(), true);
  CHECK_EQ(taken["x"].asString(), std::string("y"));
  CHECK_EQ(val.empty(), true);
}

TASK_TEST(take_from_null) {
  Json::Value val(Json::nullValue);
  Json::Value taken = val.take("any", "default");
  CHECK_EQ(taken.asString(), std::string("default"));
  CHECK_EQ(val.isNull(), true);
}

TASK_TEST(take_efficiency_check) {
  Json::Value val(Json::objectValue);
  std::string large(1000, 'x');
  val["large"] = large;

  Json::Value taken = val.take("large");
  CHECK_EQ(taken.asString(), large);
  CHECK_EQ(val.empty(), true);
}
