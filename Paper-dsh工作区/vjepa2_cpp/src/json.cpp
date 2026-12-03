#include "vjepa2/json.h"

#include <cmath>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iomanip>
#include <sstream>
#include <stdexcept>

namespace vjepa2 {
namespace {

class Parser {
 public:
  explicit Parser(const std::string& s) : s_(s) {}

  Json parse() {
    Json v = parse_value();
    ws();
    if (pos_ != s_.size()) fail("trailing characters");
    return v;
  }

 private:
  const std::string& s_;
  size_t pos_ = 0;

  [[noreturn]] void fail(const std::string& msg) {
    throw std::runtime_error("JSON parse error at byte " + std::to_string(pos_) + ": " + msg);
  }

  void ws() {
    while (pos_ < s_.size()) {
      char c = s_[pos_];
      if (c == ' ' || c == '\n' || c == '\r' || c == '\t') {
        ++pos_;
      } else {
        break;
      }
    }
  }

  char peek() {
    if (pos_ >= s_.size()) fail("unexpected end of input");
    return s_[pos_];
  }

  char get() {
    char c = peek();
    ++pos_;
    return c;
  }

  void expect(char c) {
    if (get() != c) fail(std::string("expected '") + c + "'");
  }

  Json parse_value() {
    ws();
    if (pos_ >= s_.size()) fail("unexpected end of input");
    char c = s_[pos_];
    if (c == '{') return parse_object();
    if (c == '[') return parse_array();
    if (c == '"') {
      Json j;
      j.type = Json::Type::String;
      j.str = parse_string();
      return j;
    }
    if (c == 't' || c == 'f') return parse_bool();
    if (c == 'n') return parse_null();
    return parse_number();
  }

  Json parse_object() {
    Json j;
    j.type = Json::Type::Object;
    expect('{');
    ws();
    if (peek() == '}') {
      ++pos_;
      return j;
    }
    while (true) {
      ws();
      if (peek() != '"') fail("expected object key");
      std::string key = parse_string();
      ws();
      expect(':');
      j.object.emplace(std::move(key), parse_value());
      ws();
      char c = get();
      if (c == '}') break;
      if (c != ',') fail("expected ',' or '}' in object");
    }
    return j;
  }

  Json parse_array() {
    Json j;
    j.type = Json::Type::Array;
    expect('[');
    ws();
    if (peek() == ']') {
      ++pos_;
      return j;
    }
    while (true) {
      j.array.push_back(parse_value());
      ws();
      char c = get();
      if (c == ']') break;
      if (c != ',') fail("expected ',' or ']' in array");
    }
    return j;
  }

  std::string parse_string() {
    expect('"');
    std::string out;
    while (true) {
      if (pos_ >= s_.size()) fail("unterminated string");
      char c = s_[pos_++];
      if (c == '"') break;
      if (c != '\\') {
        out.push_back(c);
        continue;
      }
      if (pos_ >= s_.size()) fail("unterminated escape");
      char e = s_[pos_++];
      switch (e) {
        case '"': out.push_back('"'); break;
        case '\\': out.push_back('\\'); break;
        case '/': out.push_back('/'); break;
        case 'b': out.push_back('\b'); break;
        case 'f': out.push_back('\f'); break;
        case 'n': out.push_back('\n'); break;
        case 'r': out.push_back('\r'); break;
        case 't': out.push_back('\t'); break;
        case 'u': {
          if (pos_ + 4 > s_.size()) fail("bad \\u escape");
          unsigned code = 0;
          for (int k = 0; k < 4; ++k) {
            char h = s_[pos_++];
            code <<= 4;
            if (h >= '0' && h <= '9') code |= (h - '0');
            else if (h >= 'a' && h <= 'f') code |= (h - 'a' + 10);
            else if (h >= 'A' && h <= 'F') code |= (h - 'A' + 10);
            else fail("bad hex in \\u escape");
          }
          // manifests are ASCII; keep low byte for safety
          out.push_back(static_cast<char>(code & 0xFF));
          break;
        }
        default: fail("unknown escape");
      }
    }
    return out;
  }

  Json parse_bool() {
    if (s_.compare(pos_, 4, "true") == 0) {
      pos_ += 4;
      return Json(true);
    }
    if (s_.compare(pos_, 5, "false") == 0) {
      pos_ += 5;
      return Json(false);
    }
    fail("invalid literal");
  }

  Json parse_null() {
    if (s_.compare(pos_, 4, "null") == 0) {
      pos_ += 4;
      return Json();
    }
    fail("invalid null");
  }

  Json parse_number() {
    size_t start = pos_;
    if (pos_ < s_.size() && (s_[pos_] == '-' || s_[pos_] == '+')) ++pos_;
    while (pos_ < s_.size()) {
      char c = s_[pos_];
      if ((c >= '0' && c <= '9') || c == '.' || c == 'e' || c == 'E' || c == '+' || c == '-') {
        ++pos_;
      } else {
        break;
      }
    }
    if (start == pos_) fail("invalid number");
    Json j;
    j.type = Json::Type::Number;
    j.number = std::strtod(s_.substr(start, pos_ - start).c_str(), nullptr);
    return j;
  }
};

void dump_string(std::ostream& os, const std::string& s) {
  os << '"';
  for (char c : s) {
    switch (c) {
      case '"': os << "\\\""; break;
      case '\\': os << "\\\\"; break;
      case '\n': os << "\\n"; break;
      case '\r': os << "\\r"; break;
      case '\t': os << "\\t"; break;
      default: os << c;
    }
  }
  os << '"';
}

}  // namespace

Json Json::parse(const std::string& text) { return Parser(text).parse(); }

Json Json::parse_file(const std::string& path) {
  std::ifstream f(path, std::ios::binary);
  if (!f) throw std::runtime_error("cannot open JSON file: " + path);
  std::ostringstream ss;
  ss << f.rdbuf();
  return parse(ss.str());
}

bool Json::has(const std::string& key) const {
  return type == Type::Object && object.count(key) > 0;
}

const Json& Json::at(const std::string& key) const {
  if (type != Type::Object) throw std::runtime_error("JSON value is not an object");
  auto it = object.find(key);
  if (it == object.end()) throw std::runtime_error("JSON object has no key: " + key);
  return it->second;
}

const Json& Json::at(size_t index) const {
  if (type != Type::Array) throw std::runtime_error("JSON value is not an array");
  if (index >= array.size()) throw std::runtime_error("JSON array index out of range");
  return array[index];
}

size_t Json::size() const {
  if (type == Type::Array) return array.size();
  if (type == Type::Object) return object.size();
  return 0;
}

std::string Json::as_string() const {
  if (type != Type::String) throw std::runtime_error("JSON value is not a string");
  return str;
}

double Json::as_number() const {
  if (type != Type::Number) throw std::runtime_error("JSON value is not a number");
  return number;
}

int64_t Json::as_int() const {
  if (type == Type::Number) return static_cast<int64_t>(number);
  if (type == Type::String) return std::stoll(str);
  throw std::runtime_error("JSON value is not an integer");
}

bool Json::as_bool() const {
  if (type != Type::Bool) throw std::runtime_error("JSON value is not a bool");
  return boolean;
}

std::vector<int64_t> Json::as_int_array() const {
  if (type != Type::Array) throw std::runtime_error("JSON value is not an array");
  std::vector<int64_t> out;
  out.reserve(array.size());
  for (const Json& v : array) out.push_back(v.as_int());
  return out;
}

std::vector<double> Json::as_number_array() const {
  if (type != Type::Array) throw std::runtime_error("JSON value is not an array");
  std::vector<double> out;
  out.reserve(array.size());
  for (const Json& v : array) out.push_back(v.as_number());
  return out;
}

std::string Json::dump(int indent) const {
  std::ostringstream os;
  dump_to(os, indent);
  return os.str();
}

void Json::dump_to(std::ostream& os, int indent) const {
  switch (type) {
    case Type::Null: os << "null"; break;
    case Type::Bool: os << (boolean ? "true" : "false"); break;
    case Type::Number: {
      double v = number;
      if (v == static_cast<int64_t>(v) && std::abs(v) < 1e15) {
        os << static_cast<int64_t>(v);
      } else {
        std::ostringstream tmp;
        tmp << std::setprecision(17) << v;
        os << tmp.str();
      }
      break;
    }
    case Type::String: dump_string(os, str); break;
    case Type::Array: {
      if (array.empty()) {
        os << "[]";
        break;
      }
      os << "[\n";
      for (size_t i = 0; i < array.size(); ++i) {
        os << std::string(indent + 2, ' ');
        array[i].dump_to(os, indent + 2);
        if (i + 1 < array.size()) os << ",";
        os << "\n";
      }
      os << std::string(indent, ' ') << "]";
      break;
    }
    case Type::Object: {
      if (object.empty()) {
        os << "{}";
        break;
      }
      os << "{\n";
      size_t i = 0;
      for (const auto& kv : object) {
        os << std::string(indent + 2, ' ');
        dump_string(os, kv.first);
        os << ": ";
        kv.second.dump_to(os, indent + 2);
        if (++i < object.size()) os << ",";
        os << "\n";
      }
      os << std::string(indent, ' ') << "}";
      break;
    }
  }
}

Json Json::object_of(std::map<std::string, Json> values) {
  Json j;
  j.type = Type::Object;
  j.object = std::move(values);
  return j;
}

Json Json::array_of(std::vector<Json> values) {
  Json j;
  j.type = Type::Array;
  j.array = std::move(values);
  return j;
}

Json& Json::set(const std::string& key, Json value) {
  type = Type::Object;
  return object[key] = std::move(value);
}

void Json::push(Json value) {
  type = Type::Array;
  array.push_back(std::move(value));
}

}  // namespace vjepa2
