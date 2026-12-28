# Samples

Put the documents for `make process-samples` here. They are customer data, so
`.gitignore` keeps everything in this directory except this file out of version
control.

`make process-samples` processes only the files matching `FILE_PATTERN`, one glob
that defaults to `*.pdf`, and names how many it leaves out. For images, run it once
per format, for example `make process-samples STACK=... FILE_PATTERN='*.png'`.
