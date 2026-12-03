#pragma once
// Minimal dependency-free JSON reader/writer (enough for weight manifests and goldens).
#include <cstdint>
#include <map>
#include <string>
#include <vector>

namespace vjepa2 {

class Json {
 public:
  enum class Type { Null, Bool, Number, String, Array, Object };

  Type type = Type::Null;
  bool boolean = false;
  double number = 0.0;
  std::string str;
  std::vector<Json> array;
  std::map<std::string, Json> object;

  Json() = default;
  explicit Json(bool b) : type(Type::Bool), boolean(b) {}
  explicit Json(double d) : type(Type::Number), number(d) {}
  explicit Json(int64_t i) : type(Type::Number), number(static_cast<double>(i)) {}
  explicit Json(const std::string& s) : type(Type::String), str(s) {}
  explicit Json(const char* s) : type(Type::String), str(s) {}

  static Json parse(const std::string& text);
  static Json parse_file(const std::string& path);

  bool is_null() const { return type == Type::Null; }
  bool is_object() const { return type == Type::Object; }
  bool is_array() const { return type == Type::Array; }
  bool is_string() const { return type == Type::String; }
  bool is_number() const { return type == Type::Number; }
  bool is_bool() const { return type == Type::Bool; }

  bool has(const std::string& key) const;
  const Json& at(const std::string& key) const;   // throws when missing
  const Json& at(size_t index) const;             // throws when out of range
  const Json& operator[](const std::string& key) const { return at(key); }
  const Json& operator[](size_t index) const { return at(index); }

  size_t size() const;
  std::string as_string() const;
  double as_number() const;
  int64_t as_int() const;
  bool as_bool() const;
  std::vector<int64_t> as_int_array() const;
  std::vector<double> as_number_array() const;

  std::string dump(int indent = 2) const;
  void dump_to(std::ostream& os, int indent) const;

  // --- builders -------------------------------------------------------------
  static Json object_of(std::map<std::string, Json> values);
  static Json array_of(std::vector<Json> values);
  Json& set(const std::string& key, Json value);
  void push(Json value);
};

}  // namespace vjepa2
