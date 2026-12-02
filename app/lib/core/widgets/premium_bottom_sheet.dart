import 'package:flutter/material.dart';

import '../theme.dart';
import 'pwony_icons.dart';

/// Builds the content of a premium modal sheet.
typedef PremiumSheetBuilder = Widget Function(BuildContext context);

/// The single presentation path for every non-primary app destination.
///
/// Every sheet shares the same white material, generous top radius, restrained
/// elevation, native drag handle and keyboard-aware sizing. Existing screen
/// widgets are passed in unchanged through [builder], so navigation does not
/// duplicate their business logic.
Future<T?> showPremiumBottomSheet<T>({
  required BuildContext context,
  required PremiumSheetBuilder builder,
  String? title,
  bool fullHeight = false,
}) {
  return showModalBottomSheet<T>(
    context: context,
    isScrollControlled: true,
    useSafeArea: true,
    isDismissible: true,
    enableDrag: true,
    backgroundColor: AppColors.pureWhite,
    elevation: 6,
    showDragHandle: true,
    barrierColor: Colors.black.withValues(alpha: 0.45),
    shape: const RoundedRectangleBorder(
      borderRadius: BorderRadius.vertical(top: Radius.circular(AppRadius.sheet)),
    ),
    constraints: const BoxConstraints(maxWidth: 720),
    builder: (context) => PremiumBottomSheet(
      title: title,
      child: builder(context),
    ),
  );
}

/// Shared white surface and sizing wrapper used by [showPremiumBottomSheet].
class PremiumBottomSheet extends StatelessWidget {
  const PremiumBottomSheet({
    super.key,
    required this.child,
    this.title,
    this.fullHeight = false,
  });

  final Widget child;
  final String? title;
  final bool fullHeight;

  @override
  Widget build(BuildContext context) {
    final double keyboardInset = MediaQuery.viewInsetsOf(context).bottom;

    // The modal already applies system safe areas. Reused screens bring their
    // own SafeArea, so clearing the inner padding avoids stacked insets while
    // viewInsets (the keyboard) stays available for the bottom padding below.
    final Widget content = MediaQuery(
      data: MediaQuery.of(context).copyWith(padding: EdgeInsets.zero),
      child: child,
    );

    final double maxHeight = fullHeight
        ? MediaQuery.sizeOf(context).height
        : MediaQuery.sizeOf(context).height * 0.92;
    return ClipRRect(
      borderRadius: const BorderRadius.vertical(
        top: Radius.circular(AppRadius.sheet),
      ),
      child: Container(
        decoration: const BoxDecoration(
          color: AppColors.pureWhite,
          borderRadius: BorderRadius.vertical(
            top: Radius.circular(AppRadius.sheet),
          ),
          boxShadow: AppShadows.lightGlass,
        ),
        child: ConstrainedBox(
          constraints: BoxConstraints(
            maxHeight: maxHeight,
          ),
          child: Padding(
            padding: EdgeInsets.only(bottom: keyboardInset),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: <Widget>[
                if (title != null) PremiumSheetHeader(title: title!),
                Flexible(fit: FlexFit.loose, child: content),
              ],
            ),
          ),
        ),
      ),
    );
  }
}

/// White sheet header with an explicit close affordance for destinations
/// whose reused screen does not provide its own back button.
class PremiumSheetHeader extends StatelessWidget {
  const PremiumSheetHeader({super.key, required this.title});

  final String title;

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.fromLTRB(22, 4, 14, 10),
      child: Row(
        children: <Widget>[
          Expanded(
            child: Text(
              title,
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
              style: const TextStyle(
                color: AppColors.primary,
                fontSize: 20,
                fontWeight: FontWeight.w600,
                letterSpacing: -0.3,
              ),
            ),
          ),
          Semantics(
            button: true,
            label: 'Close $title',
            child: IconButton(
              tooltip: 'Close',
              onPressed: () => Navigator.of(context).pop(),
              icon: const PwonyIcon(
                PwonyIconKind.close,
                size: 18,
                color: AppColors.primary,
              ),
              color: AppColors.primary,
              splashRadius: 22,
            ),
          ),
        ],
      ),
    );
  }
}
