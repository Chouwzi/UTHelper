#ifndef FLUTTER_PLUGIN_FLET_UTH_QUIZ_PLUGIN_H_
#define FLUTTER_PLUGIN_FLET_UTH_QUIZ_PLUGIN_H_

#include <windows.h>

#include <flutter/plugin_registrar_windows.h>

#include <memory>

namespace flet_uth_quiz {

struct NativeFrameSubclassState;

class FletUthQuizPlugin : public flutter::Plugin {
 public:
  static void RegisterWithRegistrar(flutter::PluginRegistrarWindows* registrar);

  explicit FletUthQuizPlugin(flutter::PluginRegistrarWindows* registrar);
  virtual ~FletUthQuizPlugin();

  FletUthQuizPlugin(const FletUthQuizPlugin&) = delete;
  FletUthQuizPlugin& operator=(const FletUthQuizPlugin&) = delete;

 private:
  void EnsureFrameSubclassInstalled(HWND root_hwnd);
  void DetachFrameSubclass();

  flutter::PluginRegistrarWindows* registrar_ = nullptr;
  int window_proc_id_ = -1;
  std::unique_ptr<NativeFrameSubclassState> frame_state_;
};

}  // namespace flet_uth_quiz

#endif  // FLUTTER_PLUGIN_FLET_UTH_QUIZ_PLUGIN_H_
