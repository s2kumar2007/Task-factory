#include "task_harness.h"
#include <json/json.h>

TASK_TEST(test_max_string_length_default) {
  Json::CharReaderBuilder builder;
  Json::Value root;
  std::string errs;
  std::string doc = "[\"hello world\", \"short\"]";
  std::unique_ptr<Json::CharReader> reader(builder.newCharReader());
  bool ok = reader->parse(doc.data(), doc.data() + doc.size(), &root, &errs);
  CHECK(ok);
  CHECK_EQ(root.size(), 2);
}

TASK_TEST(test_max_string_length_exceeded_value) {
  Json::CharReaderBuilder builder;
  builder["maxStringLength"] = 5;
  Json::Value root;
  std::string errs;
  std::string doc = "\"toolong\"";
  std::unique_ptr<Json::CharReader> reader(builder.newCharReader());
  bool ok = reader->parse(doc.data(), doc.data() + doc.size(), &root, &errs);
  CHECK(!ok);
  CHECK(errs.find("String length exceeds maximum allowed limit") != std::string::npos);
}

TASK_TEST(test_max_string_length_allowed_value) {
  Json::CharReaderBuilder builder;
  builder["maxStringLength"] = 5;
  Json::Value root;
  std::string errs;
  std::string doc = "\"short\"";
  std::unique_ptr<Json::CharReader> reader(builder.newCharReader());
  bool ok = reader->parse(doc.data(), doc.data() + doc.size(), &root, &errs);
  CHECK(ok);
  CHECK_EQ(root.asString(), "short");
}

TASK_TEST(test_max_string_length_exceeded_key) {
  Json::CharReaderBuilder builder;
  builder["maxStringLength"] = 4;
  Json::Value root;
  std::string errs;
  std::string doc = "{\"longkey\": 123}";
  std::unique_ptr<Json::CharReader> reader(builder.newCharReader());
  bool ok = reader->parse(doc.data(), doc.data() + doc.size(), &root, &errs);
  CHECK(!ok);
  CHECK(errs.find("String length exceeds maximum allowed limit") != std::string::npos);
}

TASK_TEST(test_max_string_length_allowed_key) {
  Json::CharReaderBuilder builder;
  builder["maxStringLength"] = 10;
  Json::Value root;
  std::string errs;
  std::string doc = "{\"key\": 123}";
  std::unique_ptr<Json::CharReader> reader(builder.newCharReader());
  bool ok = reader->parse(doc.data(), doc.data() + doc.size(), &root, &errs);
  CHECK(ok);
  CHECK_EQ(root["key"].asInt(), 123);
}

TASK_TEST(test_max_string_length_validation) {
  Json::CharReaderBuilder builder;
  builder["maxStringLength"] = 100;
  Json::Value invalid;
  bool valid = builder.validate(&invalid);
  CHECK(valid);
  CHECK(invalid.empty());
}
