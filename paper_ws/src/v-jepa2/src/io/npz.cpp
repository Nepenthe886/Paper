// Minimal .npz reader: ZIP central-directory parsing + zlib inflate + .npy
// header parsing (docs/SPEC.md section 9: AC trajectory files).
#include "vjepa2/io/npz.h"

#include <cctype>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <stdexcept>
#include <vector>

#ifdef VJEPA2_HAVE_ZLIB
#include <zlib.h>
#endif

namespace vjepa2 {

namespace {

uint16_t rd_u16(const unsigned char* p) {
  return static_cast<uint16_t>(p[0]) | static_cast<uint16_t>(static_cast<uint16_t>(p[1]) << 8);
}

uint32_t rd_u32(const unsigned char* p) {
  return static_cast<uint32_t>(p[0]) | (static_cast<uint32_t>(p[1]) << 8) |
         (static_cast<uint32_t>(p[2]) << 16) | (static_cast<uint32_t>(p[3]) << 24);
}

constexpr uint32_t kEocdSig = 0x06054b50u;
constexpr uint32_t kCentralSig = 0x02014b50u;
constexpr uint32_t kLocalSig = 0x04034b50u;

struct ZipEntry {
  std::string name;
  uint16_t method = 0;
  uint64_t csize = 0;
  uint64_t usize = 0;
  uint64_t local_off = 0;
};

struct NpyHeader {
  std::string descr;
  bool fortran_order = false;
  std::vector<int64_t> shape;
  size_t data_off = 0;
  bool is_object = false;
};

[[noreturn]] void npz_die(const std::string& path, const std::string& msg) {
  die("npz " + path + ": " + msg);
}

std::vector<unsigned char> read_whole_file(const std::string& path) {
  std::ifstream f(path, std::ios::binary | std::ios::ate);
  if (!f) npz_die(path, "cannot open file");
  const auto size = static_cast<int64_t>(f.tellg());
  if (size < 0) npz_die(path, "cannot determine file size");
  std::vector<unsigned char> buf(static_cast<size_t>(size));
  f.seekg(0);
  if (size > 0) f.read(reinterpret_cast<char*>(buf.data()), size);
  if (!f) npz_die(path, "short read");
  return buf;
}

std::vector<ZipEntry> read_zip_directory(const std::vector<unsigned char>& buf,
                                         const std::string& path) {
  if (buf.size() < 22) npz_die(path, "file too small to be a .npz (zip) archive");
  // Locate the end-of-central-directory record (may be followed by a comment).
  const size_t last = buf.size() - 22;
  const size_t first = buf.size() > 22 + 65535 ? buf.size() - 22 - 65535 : 0;
  size_t eocd = std::string::npos;
  for (size_t i = last + 1; i-- > first;) {
    if (rd_u32(buf.data() + i) != kEocdSig) continue;
    const uint16_t comment_len = rd_u16(buf.data() + i + 20);
    if (i + 22 + comment_len <= buf.size()) {
      eocd = i;
      break;
    }
  }
  if (eocd == std::string::npos) npz_die(path, "end-of-central-directory not found");

  const uint16_t n_entries = rd_u16(buf.data() + eocd + 10);
  const uint32_t cd_size = rd_u32(buf.data() + eocd + 12);
  const uint32_t cd_off = rd_u32(buf.data() + eocd + 16);
  if (n_entries == 0xFFFFu || cd_off == 0xFFFFFFFFu || cd_size == 0xFFFFFFFFu) {
    npz_die(path, "ZIP64 archives are not supported");
  }
  if (static_cast<size_t>(cd_off) + cd_size > buf.size()) {
    npz_die(path, "central directory out of bounds");
  }

  std::vector<ZipEntry> entries;
  entries.reserve(n_entries);
  size_t p = cd_off;
  for (uint16_t i = 0; i < n_entries; ++i) {
    if (p + 46 > buf.size() || rd_u32(buf.data() + p) != kCentralSig) {
      npz_die(path, "corrupt central directory entry");
    }
    ZipEntry e;
    e.method = rd_u16(buf.data() + p + 10);
    e.csize = rd_u32(buf.data() + p + 20);
    e.usize = rd_u32(buf.data() + p + 24);
    const uint16_t name_len = rd_u16(buf.data() + p + 28);
    const uint16_t extra_len = rd_u16(buf.data() + p + 30);
    const uint16_t comment_len = rd_u16(buf.data() + p + 32);
    e.local_off = rd_u32(buf.data() + p + 42);
    if (p + 46 + name_len > buf.size()) npz_die(path, "corrupt central directory name");
    e.name.assign(reinterpret_cast<const char*>(buf.data() + p + 46), name_len);
    entries.push_back(std::move(e));
    p += 46u + name_len + extra_len + comment_len;
  }
  return entries;
}

std::vector<unsigned char> extract_entry(const std::vector<unsigned char>& buf,
                                         const ZipEntry& e, const std::string& path) {
  if (e.local_off + 30 > buf.size() || rd_u32(buf.data() + e.local_off) != kLocalSig) {
    npz_die(path, "corrupt local header for entry '" + e.name + "'");
  }
  const unsigned char* lh = buf.data() + e.local_off;
  const uint16_t name_len = rd_u16(lh + 26);
  const uint16_t extra_len = rd_u16(lh + 28);
  const size_t data_off = static_cast<size_t>(e.local_off) + 30u + name_len + extra_len;
  if (data_off + e.csize > buf.size()) {
    npz_die(path, "truncated compressed data for entry '" + e.name + "'");
  }
  std::vector<unsigned char> out(static_cast<size_t>(e.usize));
  if (e.method == 0) {  // stored
    if (e.csize != e.usize) npz_die(path, "stored entry size mismatch for '" + e.name + "'");
    if (e.usize > 0) std::memcpy(out.data(), buf.data() + data_off, static_cast<size_t>(e.usize));
    return out;
  }
  if (e.method == 8) {  // deflate: numpy/zipfile store a *raw* deflate stream
#ifdef VJEPA2_HAVE_ZLIB
    z_stream strm{};
    strm.next_in = const_cast<Bytef*>(buf.data() + data_off);
    strm.avail_in = static_cast<uInt>(e.csize);
    strm.next_out = out.data();
    strm.avail_out = static_cast<uInt>(e.usize);
    if (inflateInit2(&strm, -MAX_WBITS) != Z_OK) {
      npz_die(path, "zlib inflateInit failed for entry '" + e.name + "'");
    }
    const int rc = inflate(&strm, Z_FINISH);
    const uLong total_out = strm.total_out;
    inflateEnd(&strm);
    if (rc != Z_STREAM_END || total_out != e.usize) {
      npz_die(path, "zlib inflate failed for entry '" + e.name + "'");
    }
    return out;
#else
    npz_die(path, "entry '" + e.name + "' is deflate-compressed but zlib support is disabled");
#endif
  }
  npz_die(path, "unsupported ZIP compression method " + std::to_string(e.method) + " for '" +
                    e.name + "'");
}

size_t find_value_pos(const std::string& header, const std::string& key) {
  const size_t k = header.find(key);
  if (k == std::string::npos) return k;
  size_t p = header.find(':', k + key.size());
  if (p == std::string::npos) return p;
  ++p;
  while (p < header.size() && std::isspace(static_cast<unsigned char>(header[p]))) ++p;
  return p;
}

NpyHeader parse_npy_header(const std::vector<unsigned char>& file, const std::string& path,
                           const std::string& name) {
  static const unsigned char kMagic[6] = {0x93, 'N', 'U', 'M', 'P', 'Y'};
  if (file.size() < 10 || std::memcmp(file.data(), kMagic, 6) != 0) {
    npz_die(path, "entry '" + name + "' is not a .npy array");
  }
  const int major = file[6];
  size_t header_start = 0;
  size_t header_len = 0;
  if (major == 1) {
    header_start = 10;
    header_len = rd_u16(file.data() + 8);
  } else if (major == 2 || major == 3) {
    header_start = 12;
    header_len = rd_u32(file.data() + 8);
  } else {
    npz_die(path, "unsupported .npy version " + std::to_string(major));
  }
  if (header_start + header_len > file.size()) {
    npz_die(path, "truncated .npy header for entry '" + name + "'");
  }
  const std::string header(reinterpret_cast<const char*>(file.data() + header_start), header_len);

  NpyHeader h;
  h.data_off = header_start + header_len;

  size_t p = find_value_pos(header, "descr");
  if (p == std::string::npos) npz_die(path, "missing 'descr' in .npy header of '" + name + "'");
  const char quote = header[p];
  if (quote != '\'' && quote != '"') npz_die(path, "malformed 'descr' in '" + name + "'");
  const size_t end = header.find(quote, p + 1);
  if (end == std::string::npos) npz_die(path, "malformed 'descr' in '" + name + "'");
  h.descr = header.substr(p + 1, end - p - 1);

  p = find_value_pos(header, "fortran_order");
  if (p == std::string::npos) {
    npz_die(path, "missing 'fortran_order' in .npy header of '" + name + "'");
  }
  if (header.compare(p, 4, "True") == 0) h.fortran_order = true;

  p = find_value_pos(header, "shape");
  if (p == std::string::npos) npz_die(path, "missing 'shape' in .npy header of '" + name + "'");
  if (header[p] != '(') npz_die(path, "malformed 'shape' in '" + name + "'");
  ++p;
  while (p < header.size() && header[p] != ')') {
    while (p < header.size() && (std::isspace(static_cast<unsigned char>(header[p])) ||
                                 header[p] == ',')) {
      ++p;
    }
    if (p >= header.size() || header[p] == ')') break;
    size_t next = p;
    while (next < header.size() &&
           (std::isdigit(static_cast<unsigned char>(header[next])) || header[next] == '-')) {
      ++next;
    }
    if (next == p) npz_die(path, "malformed 'shape' in '" + name + "'");
    h.shape.push_back(std::stoll(header.substr(p, next - p)));
    p = next;
  }
  if (h.fortran_order) {
    npz_die(path, "Fortran-ordered .npy arrays are not supported ('" + name + "'); "
                  "save with np.ascontiguousarray / np.savez (C order)");
  }
  h.is_object = (h.descr.size() >= 2 && h.descr[h.descr.size() - 1] == 'O');
  return h;
}

int64_t product_of(const std::vector<int64_t>& shape) {
  int64_t n = 1;
  for (int64_t s : shape) {
    if (s < 0) return -1;
    n *= s;
  }
  return n;
}

torch::Dtype npy_dtype(const std::string& descr, int64_t* itemsize) {
  std::string d = descr;
  if (!d.empty() && d[0] == '=') d[0] = '<';
  if (d == "<f4") {
    *itemsize = 4;
    return torch::kFloat32;
  }
  if (d == "<f8") {
    *itemsize = 8;
    return torch::kFloat64;
  }
  if (d == "<f2") {
    *itemsize = 2;
    return torch::kFloat16;
  }
  if (d == "<i4") {
    *itemsize = 4;
    return torch::kInt32;
  }
  if (d == "<i8") {
    *itemsize = 8;
    return torch::kInt64;
  }
  if (d == "<i2") {
    *itemsize = 2;
    return torch::kInt16;
  }
  if (d == "<i1" || d == "|i1") {
    *itemsize = 1;
    return torch::kInt8;
  }
  if (d == "|u1" || d == "<u1") {
    *itemsize = 1;
    return torch::kUInt8;
  }
  if (!d.empty() && d[0] == '>') {
    die("npz: big-endian .npy arrays are not supported (descr '" + descr + "')");
  }
  die("npz: unsupported .npy dtype '" + descr + "'");
}

}  // namespace

const Tensor& NpzData::at(const std::string& key) const {
  auto it = arrays.find(key);
  if (it == arrays.end()) die("npz array not found: " + key);
  return it->second;
}

NpzData load_npz(const std::string& path) {
  const std::vector<unsigned char> buf = read_whole_file(path);
  const std::vector<ZipEntry> entries = read_zip_directory(buf, path);
  NpzData out;
  for (const ZipEntry& e : entries) {
    if (e.name.size() >= 4 && e.name.compare(e.name.size() - 4, 4, ".npy") != 0) continue;
    std::string key = e.name.size() >= 4 ? e.name.substr(0, e.name.size() - 4) : e.name;
    std::vector<unsigned char> raw = extract_entry(buf, e, path);
    NpyHeader h = parse_npy_header(raw, path, e.name);
    if (h.is_object) {
      std::fprintf(stderr,
                   "[vjepa2] warning: npz %s: skipping object array '%s' "
                   "(pickled object arrays are not supported)\n",
                   path.c_str(), key.c_str());
      continue;
    }
    int64_t itemsize = 0;
    const torch::Dtype dtype = npy_dtype(h.descr, &itemsize);
    const int64_t numel = product_of(h.shape);
    if (numel < 0) npz_die(path, "negative dimension in '" + key + "'");
    const int64_t expected = numel * itemsize;
    if (static_cast<int64_t>(raw.size()) < h.data_off + expected) {
      npz_die(path, "truncated data for array '" + key + "'");
    }
    if (out.arrays.count(key)) npz_die(path, "duplicate array name '" + key + "'");
    auto opts = torch::TensorOptions().dtype(dtype);
    Tensor t = torch::from_blob(raw.data() + h.data_off, h.shape, opts).clone();
    out.arrays.emplace(std::move(key), std::move(t));
  }
  if (out.arrays.empty()) npz_die(path, "archive contains no readable .npy arrays");
  return out;
}

}  // namespace vjepa2
