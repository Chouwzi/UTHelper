#include "include/flet_uth_quiz/flet_uth_quiz_plugin_c_api.h"

#include <flutter/plugin_registrar_windows.h>

#include "flet_uth_quiz_plugin.h"

void FletUthQuizPluginCApiRegisterWithRegistrar(
    FlutterDesktopPluginRegistrarRef registrar) {
  flet_uth_quiz::FletUthQuizPlugin::RegisterWithRegistrar(
      flutter::PluginRegistrarManager::GetInstance()
          ->GetRegistrar<flutter::PluginRegistrarWindows>(registrar));
}
