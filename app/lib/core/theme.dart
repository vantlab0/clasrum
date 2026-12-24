import 'package:flutter/material.dart';

/// MingBai premium UI palette — Soft Crimson Glass: a warm white foundation,
/// translucent glass surfaces and deep crimson accents.
/// Blackboard/chalk rendering uses its own palette in `blackboard/model`.
abstract final class AppColors {
  // ── Primary identity ─────────────────────────────────────────────────
  /// MingBai primary crimson (#B42332): used only for actions, active
  /// navigation states, progress and important learning highlights.
  static const Color primary = Color(0xFFB42332);

  /// Deep wine for pressed states and rich accent gradients.
  static const Color deepWine = Color(0xFF781F2B);

  /// Soft rose for fills, disabled states and gentle highlights.
  static const Color primaryMid = Color(0xFFE9A0A5);
  static const Color iceWhite = Color(0xFFF8F7F5);

  /// Ink used for headings and body copy on light glass.
  static const Color ink = Color(0xFF28313D);

  /// Card surface gradient: crimson → rose → warm ice.
  static const Color cardGradientStart = primary;
  static const Color cardGradientMid = primaryMid;
  static const Color cardGradientEnd = iceWhite;

  /// Razor-thin light catching the top and left bevel of a physical card.
  static const Color cardEdgeHighlight = Color(0x40FFFFFF);

  static const Color accent = primary;
  static const Color blue = accent; // legacy alias

  static const Color background = Color(0xFF0A0A0A); // off-black app canvas
  static const Color surface = Color(0xFF0B0B0B); // solid black glass base
  static const Color surfaceHigh = Color(0xFF151515); // raised black glass
  static const Color white = Color(0xFFFFFFFF); // primary text/icons
  static const Color steel = Color(0xFF72849E); // steel blue-grey accent (= primaryMid)
  static const Color muted = Color(0xFFB8B8B8); // neutral secondary text
  static const Color border = Color(0xFF333333); // subtle glass edge

  /// Neutral frost tint layered over black for the heavy glass surfaces.
  static const Color glassTint = Color(0xFFFFFFFF);

  // Compatibility aliases used across the app
  static const Color chalk = white;
  static const Color chalkMuted = muted;
  static const Color outline = border;
  static const Color outlineSoft = border;
  static const Color surfaceRaised = surface;
  static const Color board = Color(0xFF000000);

  /// Legacy error alias. Errors are now neutral white on black, never red.
  static const Color red = white;

  // ── Premium warm light system ────────────────────────────────────────
  // These tokens drive the frosted-white home surface and the soft ambient
  // stage. The foundation stays warm and neutral; crimson is an accent only.
  static const Color pureWhite = Color(0xFFFFFFFF);
  static const Color softWhite = Color(0xFFF8F7F5);
  static const Color silver = Color(0xFFECE8E4);
  static const Color lightGraphite = Color(0xFFA9A29C);
  static const Color mediumGraphite = Color(0xFF6E6862);
  static const Color darkGraphite = ink;
  static const Color deepBlack = Color(0xFF080808);
  static const Color pureBlack = Color(0xFF000000);

  /// Gradient stops for the soft warm stage (top → bottom): warm white
  /// falling into a barely-there blush, never a dark full-screen gradient.
  static const Color gradientTop = Color(0xFFFBFAF8);
  static const Color gradientUpper = Color(0xFFF8F2ED);
  static const Color gradientMiddle = Color(0xFFF2E7E1);
  static const Color gradientLower = Color(0xFFEDD9D3);
  static const Color gradientBottom = Color(0xFFF8F7F5);
}

abstract final class AppSpacing {
  static const double xxs = 2;
  static const double xs = 4;
  static const double sm = 8;
  static const double md = 12;
  static const double lg = 16;
  static const double xl = 24;
  static const double xxl = 32;
}

abstract final class AppRadius {
  static const double sm = 10;
  static const double md = 14;
  static const double lg = 20;
  static const double xl = 28;
  static const double card = 22;
  static const double sheet = 32;
  static const double capsule = 999;
}

/// Restrained, realistic elevation for the light-glass material language.
/// Shadow alphas stay low so glass reads as physical without looking heavy.
abstract final class AppShadows {
  static const List<BoxShadow> lightGlass = <BoxShadow>[
    BoxShadow(
      color: Color(0x1A000000),
      blurRadius: 30,
      spreadRadius: -8,
      offset: Offset(0, 14),
    ),
    BoxShadow(
      color: Color(0x0A000000),
      blurRadius: 8,
      offset: Offset(0, 2),
    ),
  ];

  static const List<BoxShadow> floatingDock = <BoxShadow>[
    BoxShadow(
      color: Color(0x99000000),
      blurRadius: 34,
      spreadRadius: -6,
      offset: Offset(0, 16),
    ),
    BoxShadow(
      color: Color(0x40000000),
      blurRadius: 10,
      offset: Offset(0, 3),
    ),
  ];

  /// Shadow for the crimson capsule primary action on a glass surface.
  static const List<BoxShadow> primaryAction = <BoxShadow>[
    BoxShadow(
      color: Color(0x3DB42332),
      blurRadius: 16,
      spreadRadius: -3,
      offset: Offset(0, 8),
    ),
  ];

  /// Wide, low-opacity tinted shadow that makes session cards float.
  static const List<BoxShadow> sessionCard = <BoxShadow>[
    BoxShadow(
      color: Color(0x14B42332), // rgba(180, 35, 50, 0.08)
      blurRadius: 24,
      offset: Offset(0, 10),
    ),
  ];

  /// Micro-elevation for compact controls and selected states.
  static const List<BoxShadow> subtlePill = <BoxShadow>[
    BoxShadow(color: Color(0x12000000), blurRadius: 8, offset: Offset(0, 2)),
  ];
  static const List<BoxShadow> selectedChip = <BoxShadow>[
    BoxShadow(color: Color(0x33000000), blurRadius: 10, offset: Offset(0, 4)),
  ];
  static const List<BoxShadow> activeTab = <BoxShadow>[
    BoxShadow(color: Color(0x1F000000), blurRadius: 10, offset: Offset(0, 3)),
  ];
}

abstract final class AppTheme {
  static ThemeData dark() {
    final base = ThemeData(brightness: Brightness.dark, useMaterial3: true, fontFamily: 'Inter');
    const scheme = ColorScheme.dark(
      primary: AppColors.accent,
      onPrimary: AppColors.white,
      secondary: AppColors.accent,
      onSecondary: AppColors.white,
      surface: AppColors.background,
      onSurface: AppColors.white,
      onSurfaceVariant: AppColors.muted,
      outline: AppColors.border,
      outlineVariant: AppColors.border,
      error: AppColors.white,
      onError: AppColors.accent,
    );

    final textTheme = base.textTheme
        .copyWith(
          displaySmall: _display(32),
          headlineLarge: _display(28),
          headlineMedium: _display(24),
          headlineSmall: _title(22, FontWeight.w600),
          titleLarge: _title(19, FontWeight.w600),
          titleMedium: _title(16, FontWeight.w600),
          titleSmall: _title(14, FontWeight.w600),
          bodyLarge: _body(16),
          bodyMedium: _body(14),
          bodySmall: _body(12, AppColors.muted),
          labelLarge: const TextStyle(
            fontSize: 14,
            fontWeight: FontWeight.w600,
            letterSpacing: 0.2,
          ),
          labelMedium: _body(12, AppColors.muted),
        )
        .apply(
          bodyColor: AppColors.white,
          displayColor: AppColors.white,
          fontFamily: 'Inter',
        );

    final inputBorder = OutlineInputBorder(
      borderRadius: BorderRadius.circular(AppRadius.lg),
      borderSide: BorderSide(color: AppColors.border.withValues(alpha: 0.7)),
    );

    return base.copyWith(
      colorScheme: scheme,
      scaffoldBackgroundColor: AppColors.background,
      canvasColor: AppColors.surface,
      textTheme: textTheme,
      dividerTheme: DividerThemeData(
        color: AppColors.border.withValues(alpha: 0.6),
        thickness: 1,
        space: AppSpacing.lg,
      ),
      appBarTheme: AppBarThemeData(
        backgroundColor: Colors.transparent,
        surfaceTintColor: Colors.transparent,
        elevation: 0,
        scrolledUnderElevation: 0,
        centerTitle: false,
        foregroundColor: AppColors.white,
        titleTextStyle: textTheme.titleLarge,
        iconTheme: const IconThemeData(color: AppColors.white, size: 22),
      ),
      cardTheme: CardThemeData(
        color: AppColors.surface,
        surfaceTintColor: Colors.transparent,
        elevation: 0,
        margin: EdgeInsets.zero,
        shape: RoundedRectangleBorder(
          borderRadius: BorderRadius.circular(AppRadius.lg),
          side: BorderSide(color: AppColors.border.withValues(alpha: 0.7)),
        ),
      ),
      inputDecorationTheme: InputDecorationThemeData(
        filled: true,
        fillColor: AppColors.surface.withValues(alpha: 0.65),
        contentPadding:
            const EdgeInsets.symmetric(horizontal: 18, vertical: 16),
        hintStyle: textTheme.bodyMedium
            ?.copyWith(color: AppColors.muted.withValues(alpha: 0.9)),
        labelStyle: textTheme.bodyMedium?.copyWith(color: AppColors.muted),
        prefixIconColor: AppColors.muted,
        suffixIconColor: AppColors.muted,
        border: inputBorder,
        enabledBorder: inputBorder,
        focusedBorder: inputBorder.copyWith(
          borderSide: BorderSide(
            color: AppColors.glassTint.withValues(alpha: 0.85),
            width: 1.4,
          ),
        ),
        errorBorder: inputBorder.copyWith(
          borderSide: BorderSide(
            color: AppColors.glassTint.withValues(alpha: 0.55),
          ),
        ),
        focusedErrorBorder: inputBorder.copyWith(
          borderSide: BorderSide(
            color: AppColors.glassTint.withValues(alpha: 0.9),
            width: 1.4,
          ),
        ),
        errorStyle: const TextStyle(fontSize: 12, color: AppColors.white),
      ),
      filledButtonTheme: FilledButtonThemeData(
        style: FilledButton.styleFrom(
          backgroundColor: AppColors.accent,
          foregroundColor: AppColors.white,
          side: BorderSide(
            color: AppColors.glassTint.withValues(alpha: 0.22),
          ),
          minimumSize: const Size(64, 48),
          padding: const EdgeInsets.symmetric(horizontal: 20, vertical: 14),
          textStyle: const TextStyle(
            fontSize: 14,
            fontWeight: FontWeight.w600,
            letterSpacing: 0.2,
          ),
          shape: RoundedRectangleBorder(
            borderRadius: BorderRadius.circular(AppRadius.md),
          ),
          elevation: 0,
        ),
      ),
      outlinedButtonTheme: OutlinedButtonThemeData(
        style: OutlinedButton.styleFrom(
          foregroundColor: AppColors.white,
          minimumSize: const Size(64, 44),
          side: BorderSide(color: AppColors.border.withValues(alpha: 0.8)),
          textStyle: const TextStyle(fontSize: 14, fontWeight: FontWeight.w500),
          shape: RoundedRectangleBorder(
            borderRadius: BorderRadius.circular(AppRadius.md),
          ),
        ),
      ),
      textButtonTheme: TextButtonThemeData(
        style: TextButton.styleFrom(
          foregroundColor: AppColors.white,
          textStyle: const TextStyle(fontSize: 14, fontWeight: FontWeight.w500),
        ),
      ),
      iconButtonTheme: IconButtonThemeData(
        style: IconButton.styleFrom(
          foregroundColor: AppColors.white,
          iconSize: 22,
        ),
      ),
      snackBarTheme: SnackBarThemeData(
        backgroundColor: AppColors.surfaceHigh,
        contentTextStyle: textTheme.bodyMedium,
        behavior: SnackBarBehavior.floating,
        shape: RoundedRectangleBorder(
          borderRadius: BorderRadius.circular(AppRadius.md),
          side: BorderSide(color: AppColors.border.withValues(alpha: 0.6)),
        ),
        actionTextColor: AppColors.white,
      ),
      dialogTheme: DialogThemeData(
        backgroundColor: AppColors.surface,
        surfaceTintColor: Colors.transparent,
        titleTextStyle: textTheme.titleLarge,
        contentTextStyle:
            textTheme.bodyMedium?.copyWith(color: AppColors.muted, height: 1.5),
        shape: RoundedRectangleBorder(
          borderRadius: BorderRadius.circular(AppRadius.lg),
          side: BorderSide(color: AppColors.border.withValues(alpha: 0.7)),
        ),
      ),
      bottomSheetTheme: BottomSheetThemeData(
        backgroundColor: AppColors.surface,
        modalBackgroundColor: AppColors.surface,
        surfaceTintColor: Colors.transparent,
        showDragHandle: true,
        dragHandleColor: AppColors.border,
        shape: const RoundedRectangleBorder(
          borderRadius:
              BorderRadius.vertical(top: Radius.circular(AppRadius.xl)),
        ),
      ),
      progressIndicatorTheme: ProgressIndicatorThemeData(
        color: AppColors.white,
        linearTrackColor: AppColors.surfaceHigh,
        circularTrackColor: AppColors.surfaceHigh,
      ),
      switchTheme: SwitchThemeData(
        thumbColor: WidgetStateProperty.resolveWith<Color?>((states) {
          if (states.contains(WidgetState.selected)) return AppColors.white;
          return AppColors.muted;
        }),
        trackColor: WidgetStateProperty.resolveWith<Color?>((states) {
          if (states.contains(WidgetState.selected)) return AppColors.accent;
          return AppColors.surfaceHigh;
        }),
        trackOutlineColor: WidgetStateProperty.all<Color>(
          AppColors.glassTint.withValues(alpha: 0.28),
        ),
      ),
      chipTheme: ChipThemeData(
        backgroundColor: AppColors.surface.withValues(alpha: 0.7),
        selectedColor: AppColors.glassTint.withValues(alpha: 0.14),
        side: BorderSide(color: AppColors.border.withValues(alpha: 0.7)),
        labelStyle: textTheme.bodySmall?.copyWith(color: AppColors.white),
        secondaryLabelStyle:
            textTheme.bodySmall?.copyWith(color: AppColors.white),
        padding: const EdgeInsets.symmetric(
          horizontal: AppSpacing.md,
          vertical: AppSpacing.sm,
        ),
        shape: const RoundedRectangleBorder(
          borderRadius: BorderRadius.all(Radius.circular(999)),
        ),
        showCheckmark: false,
      ),
      tooltipTheme: TooltipThemeData(
        decoration: BoxDecoration(
          color: AppColors.surfaceHigh,
          borderRadius: BorderRadius.circular(AppRadius.sm),
          border: Border.all(color: AppColors.border.withValues(alpha: 0.7)),
        ),
        textStyle: textTheme.bodySmall,
        waitDuration: const Duration(milliseconds: 500),
      ),
      listTileTheme: const ListTileThemeData(
        iconColor: AppColors.muted,
        textColor: AppColors.white,
      ),
    );
  }

  static TextStyle _display(double size) => TextStyle(
        fontSize: size,
        height: 1.15,
        fontWeight: FontWeight.w600,
        letterSpacing: -0.3,
        color: AppColors.white,
      );

  static TextStyle _title(double size, FontWeight weight) => TextStyle(
        fontSize: size,
        height: 1.25,
        fontWeight: weight,
        letterSpacing: -0.1,
        color: AppColors.white,
      );

  static TextStyle _body(double size, [Color color = AppColors.white]) =>
      TextStyle(
        fontSize: size,
        height: 1.5,
        color: color,
      );
}
