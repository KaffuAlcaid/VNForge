if __name__ == "__main__":
    import multiprocessing

    multiprocessing.freeze_support()
    from vnforge.app import main

    raise SystemExit(main())
