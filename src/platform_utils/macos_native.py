"""AppKit and Notification Center adapters, loaded only inside the Mac app."""
from functools import lru_cache
import logging
import threading
import os
from uuid import uuid4

logger = logging.getLogger(__name__)


def _on_main(callback):
    from Foundation import NSThread
    from PyObjCTools.AppHelper import callAfter
    if NSThread.isMainThread():
        callback()
    else:
        callAfter(callback)


_SHOW_NOTIFICATION = 'io.github.chouwzi.uthelper.show'


def notify_existing_instance():
    from Foundation import NSDistributedNotificationCenter
    NSDistributedNotificationCenter.defaultCenter().postNotificationName_object_userInfo_deliverImmediately_(
        _SHOW_NOTIFICATION, str(os.getuid()), None, True,
    )


@lru_cache(maxsize=1)
def _show_observer_class():
    from Foundation import NSObject

    class UTHelperShowObserver(NSObject):
        def show_(self, notification):
            self.callback()

    return UTHelperShowObserver


class MacShowObserver:
    def __init__(self, callback, pending):
        self.callback = callback
        self.pending = pending
        self.target = None
        self.closed = False

    def start(self):
        def install():
            if self.closed:
                return
            from Foundation import NSDistributedNotificationCenter
            self.target = _show_observer_class().alloc().init()
            self.target.callback = self.callback
            NSDistributedNotificationCenter.defaultCenter().addObserver_selector_name_object_(
                self.target, 'show:', _SHOW_NOTIFICATION, str(os.getuid()),
            )
            if self.pending.exists():
                self.callback()
        _on_main(install)

    def close(self):
        self.closed = True

        def remove():
            from Foundation import NSDistributedNotificationCenter
            if self.target is not None:
                NSDistributedNotificationCenter.defaultCenter().removeObserver_(self.target)
                self.target = None
        _on_main(remove)


@lru_cache(maxsize=1)
def _notification_delegate_class():
    import objc
    from Foundation import NSObject, NSURL
    from AppKit import NSWorkspace
    import UserNotifications as un

    class UTHelperNotificationDelegate(NSObject, protocols=[objc.protocolNamed('UNUserNotificationCenterDelegate')]):
        def userNotificationCenter_willPresentNotification_withCompletionHandler_(self, center, notification, completion):
            completion(un.UNNotificationPresentationOptionBanner | un.UNNotificationPresentationOptionSound)

        def userNotificationCenter_didReceiveNotificationResponse_withCompletionHandler_(self, center, response, completion):
            try:
                info = response.notification().request().content().userInfo() or {}
                url = info.get('url', '')
                from gui.core.utils import is_uth_lms_url
                if is_uth_lms_url(url):
                    def open_url():
                        try:
                            NSWorkspace.sharedWorkspace().openURL_(NSURL.URLWithString_(url))
                        except Exception:
                            logger.warning('macOS notification link could not be opened')
                    _on_main(open_url)
            except Exception:
                # Never let a malformed native payload escape an Objective-C
                # delegate callback. Do not log account-owned notification data.
                logger.warning('macOS notification response could not be handled')
            finally:
                completion()

    return UTHelperNotificationDelegate


class MacNotificationCenter:
    def __init__(self):
        from Foundation import NSBundle
        import UserNotifications as un

        if NSBundle.mainBundle().bundleIdentifier() != 'io.github.chouwzi.uthelper':
            raise RuntimeError('Native notifications require the installed UTHelper app')
        self.un = un
        self.center = un.UNUserNotificationCenter.currentNotificationCenter()
        self.delegate = _notification_delegate_class().alloc().init()
        self.center.setDelegate_(self.delegate)

    def request_permission(self):
        def completed(granted, error):
            if error is not None:
                logger.warning('macOS notification authorization failed')
            else:
                logger.info('macOS notification authorization: %s', bool(granted))
        options = self.un.UNAuthorizationOptionAlert | self.un.UNAuthorizationOptionSound | self.un.UNAuthorizationOptionBadge
        self.center.requestAuthorizationWithOptions_completionHandler_(options, completed)
        logger.info('macOS native notification center initialized')

    def send(self, title, body, url='') -> bool:
        settings_ready = threading.Event()
        allowed = []

        def got_settings(settings):
            allowed.append(settings.authorizationStatus() in (
                self.un.UNAuthorizationStatusAuthorized, self.un.UNAuthorizationStatusProvisional,
            ))
            settings_ready.set()

        self.center.getNotificationSettingsWithCompletionHandler_(got_settings)
        if not settings_ready.wait(3) or not allowed or not allowed[0]:
            return False
        content = self.un.UNMutableNotificationContent.alloc().init()
        content.setTitle_(title)
        content.setBody_(body)
        content.setSound_(self.un.UNNotificationSound.defaultSound())
        content.setUserInfo_({'url': url})
        request = self.un.UNNotificationRequest.requestWithIdentifier_content_trigger_(str(uuid4()), content, None)
        done = threading.Event()
        errors = []

        def completed(error):
            errors.append(error)
            done.set()

        self.center.addNotificationRequest_withCompletionHandler_(request, completed)
        return done.wait(3) and bool(errors) and errors[0] is None


@lru_cache(maxsize=1)
def get_notification_center():
    # UNUserNotificationCenter has one weak delegate. Keep one strong adapter
    # for the lifetime of the app, including Settings' test-notification button.
    return MacNotificationCenter()


@lru_cache(maxsize=1)
def _menu_target_class():
    from Foundation import NSObject

    class UTHelperMenuTarget(NSObject):
        def open_(self, sender):
            self.owner.show_app()

        def quit_(self, sender):
            self.owner.exit_app()

    return UTHelperMenuTarget


class MacMenuBar:
    """All AppKit mutations are queued onto the existing Cocoa main run loop."""
    def __init__(self, owner, icon_path):
        self.owner = owner
        self.icon_path = icon_path
        self.item = None
        self.target = None

    def install(self, completed):
        def install_on_main():
            try:
                from AppKit import NSStatusBar, NSVariableStatusItemLength, NSMenu, NSMenuItem, NSImage
                self.target = _menu_target_class().alloc().init()
                self.target.owner = self.owner
                self.item = NSStatusBar.systemStatusBar().statusItemWithLength_(NSVariableStatusItemLength)
                image = NSImage.alloc().initWithContentsOfFile_(self.icon_path)
                button = self.item.button()
                if image is not None:
                    image.setSize_((18, 18))
                    button.setImage_(image)
                else:
                    button.setTitle_('UTH')
                button.setToolTip_('UTHelper')
                menu = NSMenu.alloc().init()
                for title, selector in [('Mở UTHelper', 'open:'), ('Thoát', 'quit:')]:
                    action = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, selector, '')
                    action.setTarget_(self.target)
                    menu.addItem_(action)
                self.item.setMenu_(menu)
                completed(True)
            except Exception:
                logger.exception('macOS menu bar initialization failed')
                try:
                    self._remove_on_main()
                except Exception:
                    logger.warning('macOS partial menu cleanup failed')
                finally:
                    completed(False)
        _on_main(install_on_main)

    def _remove_on_main(self):
        try:
            from AppKit import NSStatusBar
            if self.item is not None:
                NSStatusBar.systemStatusBar().removeStatusItem_(self.item)
        finally:
            self.item = None
            self.target = None

    def remove(self, completed):
        def remove_on_main():
            try:
                self._remove_on_main()
            finally:
                completed()
        _on_main(remove_on_main)
