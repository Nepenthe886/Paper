// Copyright 2026 SO-ARM101 real-follower bring-up.
//
// real_camera: publish the physical USB wrist camera as ROS 2 images so that
// RViz2 can show the real camera feed in place of the simulated Gazebo wrist
// camera (which the real bring-up launch disables).
//
//   device (/dev/soarm101-camera, udev symlink)  ->  OpenCV V4L2 capture
//        -> libjpeg/MJPG or YUYV decode by OpenCV
//        -> optional rotation/flip (camera mounting)
//        -> /real_camera/image_raw   (sensor_msgs/Image, rgb8)
//           /real_camera/camera_info (sensor_msgs/CameraInfo, uncalibrated)
//
// Hardware notes:
//   * The device is a UVC camera (Sonix USB2.0_CAM1, USB 05a3:9230) that the
//     udev rule installs as /dev/soarm101-camera.  If that symlink is missing
//     (udev rule not installed yet), pass a real device path such as
//     /dev/video0 or the /dev/v4l/by-id/... link via the `device` parameter.
//   * Capture uses OpenCV's V4L2 backend (the same backend the local UI camera
//     helper uses on this machine): MJPEG at the requested size/FPS is tried
//     first (the UVC module's preferred mode), and OpenCV decodes it to BGR.
//   * The physical camera could not be opened inside the development sandbox
//     (no /dev/video* nodes there); the mock_image parameter exists so the
//     ROS/RViz image path can be verified hardware-free.  Actual capture,
//     focus/exposure, and image orientation must be checked on the host.
//
// This node does not publish TF or use sim time: images are stamped with the
// system clock, which is fine for RViz2's Image display (frame_id is carried
// as metadata only).  CameraInfo is published uncalibrated (zero K/D) because
// no trustworthy intrinsic calibration is available in this workspace.
//
// Threading: one capture thread reads/publishes frames; the ROS executor only
// handles lifecycle/signals.  The node retries when the device is absent or a
// read fails, so launching before plugging the camera in is harmless.

#include <rclcpp/rclcpp.hpp>
#include <sensor_msgs/msg/camera_info.hpp>
#include <sensor_msgs/msg/image.hpp>

#include <opencv2/opencv.hpp>

#include <unistd.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <memory>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>

namespace real_bring_up
{
namespace
{
using Image = sensor_msgs::msg::Image;
using CameraInfo = sensor_msgs::msg::CameraInfo;

constexpr int kMinDimension = 64;
constexpr int kMaxDimension = 4096;
constexpr double kMinFps = 1.0;
constexpr double kMaxFps = 60.0;

bool IsSupportedTransform(const std::string & value)
{
  return value == "none" || value == "rotate_180" || value == "rotate_90_cw" ||
         value == "rotate_90_ccw" || value == "flip_horizontal" ||
         value == "flip_vertical" || value == "flip_both";
}

std::string FourccToString(int fourcc)
{
  std::string result(4, '?');
  for (int i = 0; i < 4; ++i) {
    const int c = (fourcc >> (8 * i)) & 0xFF;
    result[static_cast<std::size_t>(i)] = (c >= 32 && c < 127) ? static_cast<char>(c) : '?';
  }
  return result;
}
}  // namespace

class RealCamera : public rclcpp::Node
{
public:
  RealCamera()
  : Node("real_camera")
  {
    device_ = this->declare_parameter<std::string>("device", "/dev/soarm101-camera");
    width_ = static_cast<int>(this->declare_parameter<std::int64_t>("width", 640));
    height_ = static_cast<int>(this->declare_parameter<std::int64_t>("height", 480));
    fps_ = this->declare_parameter<double>("fps", 30.0);
    frame_id_ = this->declare_parameter<std::string>("frame_id", "wrist_camera_link");
    image_transform_ = this->declare_parameter<std::string>("image_transform", "none");
    mock_image_ = this->declare_parameter<std::string>("mock_image", "");
    reconnect_interval_s_ = this->declare_parameter<double>("reconnect_interval_s", 1.0);

    validate_parameters();
    prepare_mock_image();

    image_publisher_ = this->create_publisher<Image>(
      "/real_camera/image_raw", rclcpp::QoS(5));
    camera_info_publisher_ = this->create_publisher<CameraInfo>(
      "/real_camera/camera_info", rclcpp::QoS(5));

    RCLCPP_INFO(
      this->get_logger(),
      "[real_camera] %s: publishing /real_camera/image_raw (rgb8) and "
      "/real_camera/camera_info at up to %.1f fps, frame_id=%s, transform=%s",
      mock_image_.empty() ? "USB camera" : "MOCK image mode", fps_, frame_id_.c_str(),
      image_transform_.c_str());
    if (mock_image_.empty()) {
      RCLCPP_INFO(
        this->get_logger(),
        "[real_camera] device=%s requested %dx%d@%.1f; if the device is missing, install the "
        "udev rule (sudo bash <share>/scripts/setup_camera_udev.sh) or pass "
        "camera_device:=/dev/video0. Retrying every %.1f s while absent.",
        device_.c_str(), width_, height_, fps_, reconnect_interval_s_);
    } else {
      RCLCPP_INFO(
        this->get_logger(),
        "[real_camera] TEST MODE: publishing image file '%s' (no camera hardware is opened; "
        "use only for verification, not for real camera operation)",
        mock_image_.c_str());
    }

    capture_thread_ = std::thread(&RealCamera::CaptureLoop, this);
  }

  ~RealCamera() override
  {
    stop_.store(true);
    if (capture_thread_.joinable()) {
      capture_thread_.join();
    }
    if (capture_.isOpened()) {
      capture_.release();
    }
    RCLCPP_INFO(this->get_logger(), "[real_camera] stopped");
  }

private:
  void validate_parameters()
  {
    if (width_ < kMinDimension || width_ > kMaxDimension ||
      height_ < kMinDimension || height_ > kMaxDimension)
    {
      throw std::runtime_error("width/height must be within [64, 4096]");
    }
    if (!std::isfinite(fps_) || fps_ < kMinFps || fps_ > kMaxFps) {
      throw std::runtime_error("fps must be within [1, 60]");
    }
    if (!std::isfinite(reconnect_interval_s_) || reconnect_interval_s_ < 0.1 ||
      reconnect_interval_s_ > 30.0)
    {
      throw std::runtime_error("reconnect_interval_s must be within [0.1, 30]");
    }
    if (frame_id_.empty()) {
      throw std::runtime_error("frame_id must not be empty");
    }
    if (!IsSupportedTransform(image_transform_)) {
      throw std::runtime_error(
              "image_transform must be one of: none, rotate_180, rotate_90_cw, rotate_90_ccw, "
              "flip_horizontal, flip_vertical, flip_both (got '" + image_transform_ + "')");
    }
    if (mock_image_.empty() && device_.empty()) {
      throw std::runtime_error("device must not be empty when mock_image is not set");
    }
  }

  /// TEST MODE only: load, resize and transform the mock image once so the
  /// publishing loop can emit it at the configured rate.
  void prepare_mock_image()
  {
    if (mock_image_.empty()) {
      return;
    }
    if (::access(mock_image_.c_str(), R_OK) != 0) {
      throw std::runtime_error("mock_image '" + mock_image_ + "' is not readable");
    }
    cv::Mat loaded = cv::imread(mock_image_, cv::IMREAD_COLOR);
    if (loaded.empty()) {
      throw std::runtime_error("mock_image '" + mock_image_ + "' could not be decoded as an image");
    }
    if (loaded.cols != width_ || loaded.rows != height_) {
      cv::Mat resized;
      cv::resize(loaded, resized, cv::Size(width_, height_), 0.0, 0.0, cv::INTER_AREA);
      loaded = resized;
    }
    ApplyTransform(loaded, mock_bgr_);
    if (mock_bgr_.channels() == 4) {
      cv::Mat rgb;
      cv::cvtColor(mock_bgr_, rgb, cv::COLOR_BGRA2RGB);
      mock_rgb_ = rgb;
    } else if (mock_bgr_.channels() == 1) {
      cv::Mat rgb;
      cv::cvtColor(mock_bgr_, rgb, cv::COLOR_GRAY2RGB);
      mock_rgb_ = rgb;
    } else {
      cv::Mat rgb;
      cv::cvtColor(mock_bgr_, rgb, cv::COLOR_BGR2RGB);
      mock_rgb_ = rgb;
    }
    mock_rgb_ = mock_rgb_.clone();
  }

  void ApplyTransform(const cv::Mat & src, cv::Mat & dst) const
  {
    if (image_transform_ == "none") {
      dst = src;
    } else if (image_transform_ == "rotate_180") {
      cv::rotate(src, dst, cv::ROTATE_180);
    } else if (image_transform_ == "rotate_90_cw") {
      cv::rotate(src, dst, cv::ROTATE_90_CLOCKWISE);
    } else if (image_transform_ == "rotate_90_ccw") {
      cv::rotate(src, dst, cv::ROTATE_90_COUNTERCLOCKWISE);
    } else if (image_transform_ == "flip_horizontal") {
      cv::flip(src, dst, 1);
    } else if (image_transform_ == "flip_vertical") {
      cv::flip(src, dst, 0);
    } else {
      cv::flip(src, dst, -1);  // flip_both
    }
  }

  void SleepInterruptible(double seconds)
  {
    const auto deadline = std::chrono::steady_clock::now() +
      std::chrono::duration_cast<std::chrono::steady_clock::duration>(
      std::chrono::duration<double>(seconds));
    while (!stop_.load() && rclcpp::ok() && std::chrono::steady_clock::now() < deadline) {
      std::this_thread::sleep_for(std::chrono::milliseconds(20));
    }
  }

  bool OpenCamera()
  {
    if (::access(device_.c_str(), F_OK) != 0) {
      RCLCPP_WARN_THROTTLE(
        this->get_logger(), *this->get_clock(), 3000,
        "[real_camera] camera device %s not found; install the udev binding "
        "(sudo bash scripts/setup_camera_udev.sh) or set camera_device:=/dev/video0",
        device_.c_str());
      return false;
    }
    if (::access(device_.c_str(), R_OK | W_OK) != 0) {
      RCLCPP_WARN_THROTTLE(
        this->get_logger(), *this->get_clock(), 3000,
        "[real_camera] camera device %s is not readable/writable by this user; check the udev "
        "rule MODE (0666) or group permissions", device_.c_str());
      return false;
    }

    capture_.release();
    // Prefer OpenCV's V4L2 backend (the local UI camera helper uses the same
    // one successfully on this machine).  Fall back to the default backend
    // only if V4L2 cannot be selected at all.
    capture_.open(device_, cv::CAP_V4L2);
    if (!capture_.isOpened()) {
      capture_.open(device_);
    }
    if (!capture_.isOpened()) {
      RCLCPP_WARN_THROTTLE(
        this->get_logger(), *this->get_clock(), 3000,
        "[real_camera] failed to open camera %s (busy? permission? disconnected?); retrying",
        device_.c_str());
      return false;
    }

    // Request MJPG at the requested size/FPS.  OpenCV's V4L2 backend decodes
    // MJPEG to BGR; if MJPEG is unavailable it negotiates another format
    // (for example YUYV) automatically and we log what was actually selected.
    capture_.set(cv::CAP_PROP_FOURCC, cv::VideoWriter::fourcc('M', 'J', 'P', 'G'));
    capture_.set(cv::CAP_PROP_FRAME_WIDTH, static_cast<double>(width_));
    capture_.set(cv::CAP_PROP_FRAME_HEIGHT, static_cast<double>(height_));
    capture_.set(cv::CAP_PROP_FPS, fps_);
    capture_.set(cv::CAP_PROP_BUFFERSIZE, 1.0);

    const int actual_width = static_cast<int>(capture_.get(cv::CAP_PROP_FRAME_WIDTH));
    const int actual_height = static_cast<int>(capture_.get(cv::CAP_PROP_FRAME_HEIGHT));
    const double actual_fps = capture_.get(cv::CAP_PROP_FPS);
    const int fourcc = static_cast<int>(capture_.get(cv::CAP_PROP_FOURCC));
    RCLCPP_INFO(
      this->get_logger(),
      "[real_camera] opened %s: %dx%d @ %.1f fps, pixel format '%s' (requested %dx%d@%.1f)",
      device_.c_str(), actual_width, actual_height, actual_fps,
      FourccToString(fourcc).c_str(), width_, height_, fps_);
    if (actual_width != width_ || actual_height != height_) {
      RCLCPP_WARN(
        this->get_logger(),
        "[real_camera] camera negotiated %dx%d instead of requested %dx%d; images will carry "
        "the actual size", actual_width, actual_height, width_, height_);
    }
    return true;
  }

  void PublishRgb(const cv::Mat & rgb, const rclcpp::Time & stamp)
  {
    if (rgb.empty() || rgb.type() != CV_8UC3 || !rgb.isContinuous()) {
      RCLCPP_WARN_THROTTLE(
        this->get_logger(), *this->get_clock(), 2000,
        "[real_camera] skipping malformed RGB frame");
      return;
    }
    const std::uint32_t width = static_cast<std::uint32_t>(rgb.cols);
    const std::uint32_t height = static_cast<std::uint32_t>(rgb.rows);

    Image image;
    image.header.stamp = stamp;
    image.header.frame_id = frame_id_;
    image.height = height;
    image.width = width;
    image.encoding = "rgb8";
    image.is_bigendian = 0;
    image.step = width * 3u;
    const std::size_t bytes = static_cast<std::size_t>(width) * height * 3u;
    image.data.assign(rgb.data, rgb.data + bytes);
    image_publisher_->publish(image);

    CameraInfo info;
    info.header = image.header;
    info.width = width;
    info.height = height;
    info.distortion_model = "plumb_bob";
    info.d.assign(5, 0.0);
    info.k.fill(0.0);  // uncalibrated: no trustworthy intrinsics in this workspace
    info.r = {1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0};
    info.p.fill(0.0);
    camera_info_publisher_->publish(info);
  }

  void PublishBgrFrame(const cv::Mat & bgr)
  {
    if (bgr.empty()) {
      return;
    }
    cv::Mat bgr8;
    if (bgr.depth() != CV_8U) {
      bgr.convertTo(bgr8, CV_8U);
    } else {
      bgr8 = bgr;
    }
    // Normalise any OpenCV output layout (BGR/BGRA/gray) to 3-channel BGR
    // BEFORE the rotation/flip transform so the transform always applies.
    cv::Mat bgr_three;
    if (bgr8.channels() == 4) {
      cv::cvtColor(bgr8, bgr_three, cv::COLOR_BGRA2BGR);
    } else if (bgr8.channels() == 1) {
      cv::cvtColor(bgr8, bgr_three, cv::COLOR_GRAY2BGR);
    } else if (bgr8.channels() == 3) {
      bgr_three = bgr8;
    } else {
      RCLCPP_WARN_THROTTLE(
        this->get_logger(), *this->get_clock(), 2000,
        "[real_camera] unsupported frame channel count %d; skipping",
        bgr8.channels());
      return;
    }
    cv::Mat transformed;
    ApplyTransform(bgr_three, transformed);
    cv::Mat rgb;
    cv::cvtColor(transformed, rgb, cv::COLOR_BGR2RGB);
    PublishRgb(rgb, rclcpp::Clock(RCL_SYSTEM_TIME).now());
  }

  void MockLoop()
  {
    const auto period = std::chrono::duration_cast<std::chrono::steady_clock::duration>(
      std::chrono::duration<double>(1.0 / fps_));
    auto next = std::chrono::steady_clock::now();
    std::uint64_t frames = 0;
    while (!stop_.load() && rclcpp::ok()) {
      PublishRgb(mock_rgb_, rclcpp::Clock(RCL_SYSTEM_TIME).now());
      ++frames;
      if (frames == 1) {
        RCLCPP_INFO(
          this->get_logger(),
          "[real_camera] publishing mock image %dx%d rgb8 at %.1f fps (%s)",
          mock_rgb_.cols, mock_rgb_.rows, fps_, mock_image_.c_str());
      }
      next += period;
      const auto now = std::chrono::steady_clock::now();
      if (next < now) {
        next = now;  // don't accumulate a backlog if publishing was slow
      }
      std::this_thread::sleep_until(next);
    }
  }

  void CaptureLoop()
  {
    if (!mock_image_.empty()) {
      try {
        MockLoop();
      } catch (const std::exception & error) {
        RCLCPP_ERROR(
          this->get_logger(), "[real_camera] mock image loop failed: %s", error.what());
      }
      return;
    }

    while (!stop_.load() && rclcpp::ok()) {
      std::uint64_t frames = 0;
      bool warned_read = false;
      try {
        if (!OpenCamera()) {
          SleepInterruptible(reconnect_interval_s_);
          continue;
        }
        frames = 0;
        warned_read = false;
        while (!stop_.load() && rclcpp::ok()) {
          cv::Mat bgr;
          if (!capture_.read(bgr) || bgr.empty()) {
            if (!warned_read) {
              warned_read = true;
              RCLCPP_WARN(
                this->get_logger(),
                "[real_camera] failed to read a frame from %s; closing and retrying in %.1f s",
                device_.c_str(), reconnect_interval_s_);
            }
            break;
          }
          PublishBgrFrame(bgr);
          ++frames;
          if (frames == 1) {
            RCLCPP_INFO(
              this->get_logger(),
              "[real_camera] first frame published: %dx%d bgr->rgb8, frame_id=%s",
              bgr.cols, bgr.rows, frame_id_.c_str());
          }
        }
      } catch (const cv::Exception & error) {
        // OpenCV throws on malformed frames / backend failures.  Never let an
        // exception escape the capture thread (std::terminate would kill the
        // whole node); close the device, report and retry.
        RCLCPP_WARN_THROTTLE(
          this->get_logger(), *this->get_clock(), 2000,
          "[real_camera] OpenCV exception while capturing from %s: %s; closing and retrying",
          device_.c_str(), error.what());
      } catch (const std::exception & error) {
        RCLCPP_WARN_THROTTLE(
          this->get_logger(), *this->get_clock(), 2000,
          "[real_camera] capture loop error on %s: %s; closing and retrying",
          device_.c_str(), error.what());
      }
      capture_.release();
      if (!stop_.load() && rclcpp::ok()) {
        SleepInterruptible(reconnect_interval_s_);
      }
    }
  }

  std::string device_;
  int width_{640};
  int height_{480};
  double fps_{30.0};
  std::string frame_id_{"wrist_camera_link"};
  std::string image_transform_{"none"};
  std::string mock_image_;
  double reconnect_interval_s_{1.0};

  rclcpp::Publisher<Image>::SharedPtr image_publisher_;
  rclcpp::Publisher<CameraInfo>::SharedPtr camera_info_publisher_;
  cv::VideoCapture capture_;
  cv::Mat mock_bgr_;
  cv::Mat mock_rgb_;
  std::thread capture_thread_;
  std::atomic<bool> stop_{false};
};

}  // namespace real_bring_up

int main(int argc, char ** argv)
{
  rclcpp::init(argc, argv);
  int exit_code = 0;
  try {
    auto node = std::make_shared<real_bring_up::RealCamera>();
    rclcpp::spin(node);
  } catch (const std::exception & error) {
    RCLCPP_FATAL(
      rclcpp::get_logger("real_camera"), "real_camera failed: %s", error.what());
    exit_code = 1;
  }
  if (rclcpp::ok()) {
    rclcpp::shutdown();
  }
  return exit_code;
}
